"""Ingestion pipeline for IMAP email attachments, local watch folders, and manual PDF uploads."""

from __future__ import annotations

import email
import hashlib
import imaplib
import logging
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from email.header import decode_header
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

from app.ai_enhancer import enhance_with_ai
from app.config import AppConfig
from app.database import Database
from app.parser import parse_pdf_receipt

logger = logging.getLogger(__name__)


@dataclass
class IngestResult:
    receipt_id: int | None
    status: str  # imported | duplicate | error
    filename: str
    merchant: str = ""
    total_amount: float = 0.0
    item_count: int = 0
    error: str = ""
    receipt_date: str = ""


def _already_stored(filename: str, known: dict[str, Any]) -> IngestResult:
    """Duplicate result that names the receipt already stored."""
    return IngestResult(
        receipt_id=known["id"],
        status="duplicate",
        filename=filename,
        merchant=known["merchant"],
        total_amount=known["total_amount"],
        receipt_date=known["receipt_date"],
    )


def _decode_mime_header(raw_header: str | None) -> str:
    if not raw_header:
        return ""
    parts = decode_header(raw_header)
    decoded: list[str] = []
    for chunk, charset in parts:
        if isinstance(chunk, bytes):
            try:
                decoded.append(chunk.decode(charset or "utf-8", errors="replace"))
            except LookupError:
                decoded.append(chunk.decode("utf-8", errors="replace"))
        else:
            decoded.append(str(chunk))
    return "".join(decoded)


def _safe_filename(name: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9._-]+", "_", name.strip())
    return cleaned[:120] or "kassenbon.pdf"


def _write_to_archive_folder(
    config: AppConfig,
    pdf_bytes: bytes,
    receipt_date: str,
    merchant: str,
    file_hash: str,
    filename: str,
) -> Path | None:
    """Optionally mirror an imported PDF into a user-visible archive folder (e.g. /share/kassenbons/archiv/YYYY)."""
    archive_root_str = (config.archive_folder or "").strip()
    if not archive_root_str:
        return None
    try:
        year = receipt_date[:4] if len(receipt_date) >= 4 and receipt_date[:4].isdigit() else str(date.today().year)
        target_dir = Path(archive_root_str) / year
        target_dir.mkdir(parents=True, exist_ok=True)
        safe_merchant = _safe_filename(merchant).strip("_") or "Haendler"
        safe_orig = _safe_filename(filename)
        if not safe_orig.lower().endswith(".pdf"):
            safe_orig += ".pdf"
        archive_name = f"{receipt_date}_{safe_merchant}_{file_hash[:8]}_{safe_orig}"
        target_path = target_dir / archive_name
        if not target_path.exists():
            target_path.write_bytes(pdf_bytes)
        return target_path
    except Exception as exc:
        logger.warning("Could not write PDF to archive_folder '%s': %s", archive_root_str, exc)
        return None


def backfill_archive_folder(db: Database, config: AppConfig) -> dict[str, Any]:
    """Copy all already-imported PDFs from /data/pdfs into the configured archive_folder."""
    archive_root_str = (config.archive_folder or "").strip()
    if not archive_root_str:
        return {"enabled": False, "copied": 0, "skipped": 0, "missing": 0, "archive_folder": ""}

    copied = 0
    skipped = 0
    missing = 0
    receipts = db.list_receipts(limit=5000)
    for rec in receipts:
        pdf_path_str = rec.get("pdf_path") or ""
        if not pdf_path_str or not Path(pdf_path_str).is_file():
            missing += 1
            continue
        year = rec["receipt_date"][:4] if len(rec["receipt_date"]) >= 4 else str(date.today().year)
        safe_merchant = _safe_filename(rec["merchant"]).strip("_") or "Haendler"
        safe_orig = _safe_filename(rec["filename"])
        if not safe_orig.lower().endswith(".pdf"):
            safe_orig += ".pdf"
        target_dir = Path(archive_root_str) / year
        target_path = target_dir / f"{rec['receipt_date']}_{safe_merchant}_{rec['file_hash'][:8]}_{safe_orig}"
        if target_path.exists():
            skipped += 1
            continue
        target_dir.mkdir(parents=True, exist_ok=True)
        target_path.write_bytes(Path(pdf_path_str).read_bytes())
        copied += 1

    return {
        "enabled": True,
        "copied": copied,
        "skipped": skipped,
        "missing": missing,
        "archive_folder": archive_root_str,
    }


def ingest_pdf_bytes(
    db: Database,
    config: AppConfig,
    pdf_bytes: bytes,
    filename: str,
    source: str,
    source_ref: str = "",
    fallback_date: date | None = None,
) -> IngestResult:
    """Deduplicate, archive, parse (local + optional hybrid AI), and store a single PDF receipt."""
    file_hash = hashlib.sha256(pdf_bytes).hexdigest()
    known = db.find_same_receipt(file_hash=file_hash)
    if known:
        return _already_stored(filename, known)

    try:
        custom_rules = db.list_rules()
        parsed = parse_pdf_receipt(
            pdf_bytes=pdf_bytes,
            filename=filename,
            custom_rules=custom_rules,
            ocr_enabled=config.ocr_enabled,
            currency=config.currency,
            fallback_date=fallback_date,
        )
        if source == "upload" and not parsed.raw_text.strip():
            # Storing it would create an empty 0 € receipt and block a second attempt as a duplicate
            return IngestResult(
                receipt_id=None,
                status="error",
                filename=filename,
                error="Kein Text erkannt (Scan unlesbar oder OCR abgebrochen).",
            )
        known = db.find_same_receipt(raw_text=parsed.raw_text)
        if known:
            return _already_stored(filename, known)
        parsed = enhance_with_ai(config=config, local_result=parsed, custom_rules=custom_rules)
        parsed = db.apply_known_categories(parsed)

        # Persist original PDF in data_dir/pdfs for later viewing or re-parsing
        config.pdf_dir.mkdir(parents=True, exist_ok=True)
        stored_name = f"{parsed.receipt_date}_{file_hash[:12]}_{_safe_filename(filename)}"
        if not stored_name.lower().endswith(".pdf"):
            stored_name += ".pdf"
        stored_path = config.pdf_dir / stored_name
        stored_path.write_bytes(pdf_bytes)

        # Optionally mirror to Samba/media archive folder (grouped by year)
        _write_to_archive_folder(
            config=config,
            pdf_bytes=pdf_bytes,
            receipt_date=parsed.receipt_date,
            merchant=parsed.merchant,
            file_hash=file_hash,
            filename=filename,
        )

        receipt_id = db.save_receipt(
            parsed=parsed,
            file_hash=file_hash,
            source=source,
            filename=filename,
            pdf_path=str(stored_path),
            source_ref=source_ref,
        )
        return IngestResult(
            receipt_id=receipt_id,
            status="imported",
            filename=filename,
            merchant=parsed.merchant,
            total_amount=parsed.total_amount,
            item_count=len(parsed.items),
            receipt_date=parsed.receipt_date,
        )
    except Exception as exc:
        logger.exception("Failed to ingest PDF '%s': %s", filename, exc)
        return IngestResult(receipt_id=None, status="error", filename=filename, error=str(exc))


def sync_watch_folder(db: Database, config: AppConfig) -> dict[str, Any]:
    """Scan local Home Assistant watch folder (/share/kassenbons) for PDF receipts."""
    summary = {"found": 0, "imported": 0, "duplicates": 0, "errors": 0, "details": []}
    if not config.watch_folder:
        return summary

    folder = Path(config.watch_folder)
    if not folder.exists():
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            return summary

    archive_root: Path | None = None
    if (config.archive_folder or "").strip():
        try:
            archive_root = Path(config.archive_folder).resolve()
        except OSError:
            archive_root = None

    pdf_files = sorted(folder.rglob("*.pdf")) + sorted(folder.rglob("*.PDF"))
    seen_paths: set[Path] = set()
    for path in pdf_files:
        if path in seen_paths or not path.is_file():
            continue
        # Skip files inside archive_folder if archive_folder is a subfolder of watch_folder
        if archive_root is not None:
            try:
                path.resolve().relative_to(archive_root)
                continue
            except ValueError:
                pass
        seen_paths.add(path)
        summary["found"] += 1
        try:
            pdf_bytes = path.read_bytes()
            mtime_dt = datetime.fromtimestamp(path.stat().st_mtime).date()
            res = ingest_pdf_bytes(
                db=db,
                config=config,
                pdf_bytes=pdf_bytes,
                filename=path.name,
                source="folder",
                source_ref=str(path),
                fallback_date=mtime_dt,
            )
            if res.status == "imported":
                summary["imported"] += 1
            elif res.status == "duplicate":
                summary["duplicates"] += 1
            else:
                summary["errors"] += 1
            summary["details"].append(res.__dict__)
        except Exception as exc:
            summary["errors"] += 1
            logger.warning("Could not read file %s: %s", path, exc)

    return summary


def sync_imap(db: Database, config: AppConfig) -> dict[str, Any]:
    """Fetch PDF receipt attachments from configured IMAP mailbox."""
    summary = {"found": 0, "imported": 0, "duplicates": 0, "errors": 0, "details": [], "error_message": ""}
    if not config.imap_enabled:
        return summary
    if not config.imap_host or not config.imap_username or not config.imap_password:
        summary["error_message"] = "IMAP aktiviert, aber Host/Benutzername/Passwort unvollständig."
        return summary

    conn: imaplib.IMAP4 | None = None
    try:
        if config.imap_use_ssl:
            conn = imaplib.IMAP4_SSL(config.imap_host, config.imap_port, timeout=30)
        else:
            conn = imaplib.IMAP4(config.imap_host, config.imap_port, timeout=30)
            try:
                conn.starttls()
            except Exception:
                pass

        conn.login(config.imap_username, config.imap_password)
        folder = config.imap_folder or "INBOX"
        status, _ = conn.select(f'"{folder}"')
        if status != "OK":
            raise RuntimeError(f"IMAP-Ordner '{folder}' konnte nicht geöffnet werden.")

        since_date = (date.today() - timedelta(days=max(1, config.imap_lookback_days))).strftime("%d-%b-%Y")
        status, data = conn.uid("search", None, "SINCE", since_date)
        if status != "OK" or not data or not data[0]:
            return summary

        uids = data[0].split()
        subject_filters = [k.lower() for k in config.subject_keywords]
        sender_filters = [k.lower() for k in config.sender_keywords]

        for uid in uids:
            try:
                # First fetch headers only for fast filtering
                h_status, h_data = conn.uid("fetch", uid, "(BODY.PEEK[HEADER.FIELDS (SUBJECT FROM DATE)])")
                if h_status != "OK" or not h_data or not isinstance(h_data[0], tuple):
                    continue
                header_msg = email.message_from_bytes(h_data[0][1])
                subject = _decode_mime_header(header_msg.get("Subject"))
                sender = _decode_mime_header(header_msg.get("From"))

                if subject_filters and not any(kw in subject.lower() for kw in subject_filters):
                    if not (sender_filters and any(kw in sender.lower() for kw in sender_filters)):
                        continue
                elif sender_filters and not any(kw in sender.lower() for kw in sender_filters):
                    continue

                # Fetch full message to inspect PDF attachments
                m_status, m_data = conn.uid("fetch", uid, "(RFC822)")
                if m_status != "OK" or not m_data or not isinstance(m_data[0], tuple):
                    continue
                msg = email.message_from_bytes(m_data[0][1])

                mail_date: date | None = None
                try:
                    if msg.get("Date"):
                        mail_date = parsedate_to_datetime(msg.get("Date")).date()
                except Exception:
                    mail_date = None

                found_pdf_in_mail = False
                for part in msg.walk():
                    content_type = (part.get_content_type() or "").lower()
                    raw_fname = part.get_filename()
                    fname = _decode_mime_header(raw_fname) if raw_fname else ""
                    is_pdf = content_type == "application/pdf" or fname.lower().endswith(".pdf")
                    if not is_pdf:
                        continue
                    payload = part.get_payload(decode=True)
                    if not payload:
                        continue

                    found_pdf_in_mail = True
                    summary["found"] += 1
                    res = ingest_pdf_bytes(
                        db=db,
                        config=config,
                        pdf_bytes=payload,
                        filename=fname or f"imap_{uid.decode()}.pdf",
                        source="imap",
                        source_ref=f"{sender} | {subject}"[:200],
                        fallback_date=mail_date,
                    )
                    if res.status == "imported":
                        summary["imported"] += 1
                    elif res.status == "duplicate":
                        summary["duplicates"] += 1
                    else:
                        summary["errors"] += 1
                    summary["details"].append(res.__dict__)

                # Optionally move processed email to target folder
                if found_pdf_in_mail and config.imap_processed_folder:
                    target = f'"{config.imap_processed_folder}"'
                    cp_status, _ = conn.uid("copy", uid, target)
                    if cp_status == "OK":
                        conn.uid("store", uid, "+FLAGS", r"(\Deleted)")
            except Exception as mail_exc:
                summary["errors"] += 1
                logger.warning("Error processing IMAP message UID %s: %s", uid, mail_exc)

        if config.imap_processed_folder:
            try:
                conn.expunge()
            except Exception:
                pass
    except Exception as exc:
        summary["errors"] += 1
        summary["error_message"] = str(exc)
        logger.error("IMAP sync failed: %s", exc)
    finally:
        if conn is not None:
            try:
                conn.logout()
            except Exception:
                pass

    return summary


def run_full_sync(db: Database, config: AppConfig, trigger: str = "manual") -> dict[str, Any]:
    """Run both IMAP and local watch folder ingestion and record a sync log entry."""
    log_id = db.start_sync_log(trigger=trigger)
    imap_res = sync_imap(db, config)
    folder_res = sync_watch_folder(db, config)

    total_imported = imap_res["imported"] + folder_res["imported"]
    total_dups = imap_res["duplicates"] + folder_res["duplicates"]
    total_errors = imap_res["errors"] + folder_res["errors"]

    messages = []
    if config.imap_enabled:
        if imap_res.get("error_message"):
            messages.append(f"IMAP-Fehler: {imap_res['error_message']}")
        else:
            messages.append(f"IMAP: {imap_res['imported']} neu ({imap_res['duplicates']} bekannt)")
    messages.append(f"Ordner: {folder_res['imported']} neu ({folder_res['duplicates']} bekannt)")

    status = "error" if (total_errors > 0 and total_imported == 0 and imap_res.get("error_message")) else "ok"
    summary_msg = " | ".join(messages)

    db.finish_sync_log(
        log_id=log_id,
        status=status,
        imap_found=imap_res["found"],
        folder_found=folder_res["found"],
        imported_count=total_imported,
        skipped_duplicates=total_dups,
        error_count=total_errors,
        message=summary_msg,
    )

    return {
        "log_id": log_id,
        "status": status,
        "trigger": trigger,
        "imap": imap_res,
        "folder": folder_res,
        "imported_count": total_imported,
        "skipped_duplicates": total_dups,
        "error_count": total_errors,
        "message": summary_msg,
    }
