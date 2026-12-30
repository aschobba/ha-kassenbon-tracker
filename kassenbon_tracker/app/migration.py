"""One-time takeover of receipts from another installation, using its Home Assistant backup.

Home Assistant treats a fork as a different add-on with its own empty /data. Placing the (unencrypted) backup
of the old add-on in /share/kassenbon_import/ moves database and PDFs over on the next start.
"""

from __future__ import annotations

import logging
import os
import shutil
import sqlite3
import tarfile
import tempfile
from contextlib import closing
from pathlib import Path, PurePosixPath

logger = logging.getLogger(__name__)

IMPORT_DIR = Path("/share/kassenbon_import")
DB_NAME = "kassenbon_tracker.db"


def _receipt_count(db_path: Path) -> int:
    """Number of receipts; raises sqlite3.Error if the file is damaged or no receipt database."""
    with closing(sqlite3.connect(str(db_path))) as conn:
        if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise sqlite3.DatabaseError("integrity check failed")
        conn.execute("SELECT 1 FROM receipt_items LIMIT 1")
        return int(conn.execute("SELECT COUNT(*) FROM receipts").fetchone()[0])


def _extract(archive: tarfile.TarFile, target: Path) -> None:
    """Copy database and PDFs into target. File names come from the archive, directories never do."""
    for member in archive:
        if not member.isfile():
            continue
        path = PurePosixPath(member.name)
        source = archive.extractfile(member)
        if source is None:
            continue
        if path.name.endswith((".tar", ".tar.gz", ".tgz")) and "kassenbon_tracker" in path.name:
            # Full backup file: the add-on's own archive is nested inside
            with tarfile.open(fileobj=source, mode="r|*") as inner:
                _extract(inner, target)
        elif path.name == DB_NAME or path.name == f"{DB_NAME}-journal":
            with (target / path.name).open("wb") as out:
                shutil.copyfileobj(source, out)
        elif path.parent.name == "pdfs" and path.suffix.lower() == ".pdf":
            with (target / "pdfs" / path.name).open("wb") as out:
                shutil.copyfileobj(source, out)


def import_backup(data_dir: Path, import_dir: Path = IMPORT_DIR) -> int:
    """Import the newest backup from import_dir if this installation has no receipts yet. Returns the count."""
    if not import_dir.is_dir():
        return 0
    backups = [p for p in import_dir.iterdir() if p.is_file() and p.name.endswith((".tar", ".tar.gz", ".tgz"))]
    if not backups:
        return 0
    db_path = data_dir / DB_NAME
    backup = max(backups, key=lambda p: p.stat().st_mtime)
    try:
        if db_path.exists() and _receipt_count(db_path) > 0:
            logger.warning("Backup import skipped: this installation already contains receipts.")
            return 0
        # Temporary folder inside data_dir, so that the final move is atomic
        with tempfile.TemporaryDirectory(dir=data_dir, prefix="import_") as tmp:
            staged = Path(tmp)
            (staged / "pdfs").mkdir()
            with tarfile.open(backup, mode="r|*") as archive:
                _extract(archive, staged)
            if not (staged / DB_NAME).exists():
                raise ValueError("no Kassenbon Tracker database found (is the backup encrypted?)")
            count = _receipt_count(staged / DB_NAME)
            pdf_dir = data_dir / "pdfs"
            pdf_dir.mkdir(parents=True, exist_ok=True)
            pdfs = list((staged / "pdfs").iterdir())
            for pdf in pdfs:
                os.replace(pdf, pdf_dir / pdf.name)
            os.replace(staged / DB_NAME, db_path)
        logger.warning("Backup import finished: %d receipts and %d PDFs from %s.", count, len(pdfs), backup.name)
    except Exception as exc:
        logger.error("Backup import from %s failed, nothing was changed: %s", backup.name, exc)
        return 0
    try:
        backup.rename(backup.with_name(backup.name + ".imported"))
    except OSError as exc:
        logger.warning("Could not rename %s: %s", backup.name, exc)
    return count
