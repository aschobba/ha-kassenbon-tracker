"""SQLite persistence layer for receipts, line items, custom rules, and sync history."""

from __future__ import annotations

import difflib
import json
import re
import sqlite3
from collections import Counter
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from app.categorizer import (
    CustomRule,
    categorize_item,
    match_custom_rule,
    match_strong_rule,
    unify_product_group,
)
from app.parser import ParsedItem, ParsedReceipt, normalize_merchant


SCHEMA_SQL = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS receipts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    file_hash TEXT NOT NULL UNIQUE,
    source TEXT NOT NULL,
    source_ref TEXT DEFAULT '',
    filename TEXT NOT NULL,
    pdf_path TEXT DEFAULT '',
    merchant TEXT NOT NULL,
    receipt_date TEXT NOT NULL,
    receipt_time TEXT DEFAULT '',
    total_amount REAL NOT NULL DEFAULT 0.0,
    currency TEXT NOT NULL DEFAULT 'EUR',
    parser_used TEXT NOT NULL DEFAULT 'local',
    confidence REAL NOT NULL DEFAULT 0.0,
    warnings_json TEXT DEFAULT '[]',
    raw_text TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_receipts_date ON receipts(receipt_date);
CREATE INDEX IF NOT EXISTS idx_receipts_merchant ON receipts(merchant);

CREATE TABLE IF NOT EXISTS receipt_items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    receipt_id INTEGER NOT NULL REFERENCES receipts(id) ON DELETE CASCADE,
    raw_name TEXT NOT NULL,
    product_group TEXT NOT NULL,
    category TEXT NOT NULL,
    quantity REAL NOT NULL DEFAULT 1.0,
    unit TEXT NOT NULL DEFAULT 'Stk',
    unit_price REAL NOT NULL DEFAULT 0.0,
    total_price REAL NOT NULL DEFAULT 0.0,
    tax_class TEXT DEFAULT '',
    is_deposit INTEGER NOT NULL DEFAULT 0,
    is_discount INTEGER NOT NULL DEFAULT 0,
    manual_override INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_items_receipt ON receipt_items(receipt_id);
CREATE INDEX IF NOT EXISTS idx_items_category ON receipt_items(category);
CREATE INDEX IF NOT EXISTS idx_items_group ON receipt_items(product_group);

CREATE TABLE IF NOT EXISTS custom_rules (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    pattern TEXT NOT NULL,
    match_type TEXT NOT NULL DEFAULT 'contains',
    category TEXT NOT NULL,
    product_group TEXT NOT NULL DEFAULT '',
    priority INTEGER NOT NULL DEFAULT 100,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sync_logs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT DEFAULT '',
    trigger TEXT NOT NULL DEFAULT 'manual',
    status TEXT NOT NULL DEFAULT 'running',
    imap_found INTEGER NOT NULL DEFAULT 0,
    folder_found INTEGER NOT NULL DEFAULT 0,
    imported_count INTEGER NOT NULL DEFAULT 0,
    skipped_duplicates INTEGER NOT NULL DEFAULT 0,
    error_count INTEGER NOT NULL DEFAULT 0,
    message TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS confirmed_different (
    receipt_a INTEGER NOT NULL REFERENCES receipts(id) ON DELETE CASCADE,
    receipt_b INTEGER NOT NULL REFERENCES receipts(id) ON DELETE CASCADE,
    PRIMARY KEY (receipt_a, receipt_b)
);

CREATE TABLE IF NOT EXISTS ui_preferences (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Database:
    def __init__(self, db_path: Path):
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)
            self._normalize_merchants(conn)

    @staticmethod
    def _normalize_merchants(conn: sqlite3.Connection) -> None:
        """One-time migration: merge branch names stored by earlier versions (e.g. "REWE Markt GmbH") into the chain name."""
        migration_key = "migration_normalize_merchants_v1"
        done = conn.execute(
            "SELECT 1 FROM ui_preferences WHERE key = ?", (migration_key,)
        ).fetchone()
        if done:
            return
        rows = conn.execute("SELECT DISTINCT merchant FROM receipts").fetchall()
        if not rows:
            return
        for row in rows:
            canonical = normalize_merchant(row["merchant"])
            if canonical and canonical != row["merchant"]:
                conn.execute("UPDATE receipts SET merchant = ? WHERE merchant = ?", (canonical, row["merchant"]))
        conn.execute(
            "INSERT OR REPLACE INTO ui_preferences (key, value, updated_at) VALUES (?, '1', ?)",
            (migration_key, _utcnow()),
        )

    # --- Receipts ---

    def receipt_exists_by_hash(self, file_hash: str) -> bool:
        with self.connect() as conn:
            row = conn.execute("SELECT 1 FROM receipts WHERE file_hash = ?", (file_hash,)).fetchone()
            return row is not None

    def find_same_receipt(self, file_hash: str = "", raw_text: str = "") -> dict[str, Any] | None:
        """Stored receipt with the same file, or with exactly the same text (same scan saved as another file)."""
        text = raw_text if len(raw_text.strip()) >= 80 else ""
        with self.connect() as conn:
            row = conn.execute(
                "SELECT id, merchant, receipt_date, total_amount FROM receipts "
                "WHERE file_hash = ? OR (? != '' AND raw_text = ?) LIMIT 1",
                (file_hash, text, text),
            ).fetchone()
            return dict(row) if row else None

    def save_receipt(
        self,
        parsed: ParsedReceipt,
        file_hash: str,
        source: str,
        filename: str,
        pdf_path: str = "",
        source_ref: str = "",
    ) -> int:
        now = _utcnow()
        with self.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO receipts (
                    file_hash, source, source_ref, filename, pdf_path,
                    merchant, receipt_date, receipt_time, total_amount,
                    currency, parser_used, confidence, warnings_json,
                    raw_text, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    file_hash,
                    source,
                    source_ref,
                    filename,
                    pdf_path,
                    parsed.merchant,
                    parsed.receipt_date,
                    parsed.receipt_time,
                    round(parsed.total_amount, 2),
                    parsed.currency,
                    parsed.parser_used,
                    round(parsed.confidence, 2),
                    json.dumps(parsed.warnings, ensure_ascii=False),
                    parsed.raw_text,
                    now,
                    now,
                ),
            )
            receipt_id = int(cur.lastrowid)
            self._insert_items(conn, receipt_id, parsed.items)
            self._link_loyalty_discounts(conn, receipt_id)
            return receipt_id

    def replace_receipt_parse(self, receipt_id: int, parsed: ParsedReceipt) -> None:
        now = _utcnow()
        with self.connect() as conn:
            manual_rows = conn.execute(
                "SELECT * FROM receipt_items WHERE receipt_id = ? AND manual_override = 1 ORDER BY id",
                (receipt_id,),
            ).fetchall()
            kept, lost = self._match_manual_overrides(manual_rows, parsed.items)
            warnings = list(parsed.warnings)
            if lost:
                warnings.append(
                    f"{lost} manuelle Korrektur(en) konnten beim Neu-Auslesen nicht zugeordnet werden."
                )
            conn.execute(
                """
                UPDATE receipts
                SET merchant = ?, receipt_date = ?, receipt_time = ?,
                    total_amount = ?, parser_used = ?, confidence = ?,
                    warnings_json = ?, raw_text = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    parsed.merchant,
                    parsed.receipt_date,
                    parsed.receipt_time,
                    round(parsed.total_amount, 2),
                    parsed.parser_used,
                    round(parsed.confidence, 2),
                    json.dumps(warnings, ensure_ascii=False),
                    parsed.raw_text,
                    now,
                    receipt_id,
                ),
            )
            conn.execute("DELETE FROM receipt_items WHERE receipt_id = ?", (receipt_id,))
            self._insert_items(conn, receipt_id, parsed.items)
            new_ids = [
                r["id"]
                for r in conn.execute(
                    "SELECT id FROM receipt_items WHERE receipt_id = ? ORDER BY id", (receipt_id,)
                ).fetchall()
            ]
            for idx, row in kept.items():
                conn.execute(
                    "UPDATE receipt_items SET category = ?, product_group = ?, manual_override = 1 WHERE id = ?",
                    (row["category"], row["product_group"], new_ids[idx]),
                )
            self._link_loyalty_discounts(conn, receipt_id)

    @staticmethod
    def _link_loyalty_discounts(conn: sqlite3.Connection, receipt_id: int | None = None) -> int:
        """File "Treuerabatt" under the item printed directly above it, so that category totals are net prices.

        The printed lines stay as they are: 20,95 for the glass and -19,95 discount count as 1,00 for its category.
        """
        rows = conn.execute(
            "SELECT * FROM receipt_items WHERE ? IS NULL OR receipt_id = ? ORDER BY receipt_id, id",
            (receipt_id, receipt_id),
        ).fetchall()
        changed = 0
        for item, discount in zip(rows, rows[1:]):
            if (
                discount["receipt_id"] == item["receipt_id"]
                and re.match(r"\W*treuerabatt\b", discount["raw_name"], re.IGNORECASE)
                and not discount["manual_override"]
                and not (item["is_deposit"] or item["is_discount"])
                and 0 < -discount["total_price"] <= item["total_price"]
                and (discount["category"], discount["product_group"]) != (item["category"], item["product_group"])
            ):
                conn.execute(
                    "UPDATE receipt_items SET category = ?, product_group = ? WHERE id = ?",
                    (item["category"], item["product_group"], discount["id"]),
                )
                changed += 1
        return changed

    @staticmethod
    def _match_manual_overrides(
        manual_rows: list[sqlite3.Row], items: list[ParsedItem]
    ) -> tuple[dict[int, sqlite3.Row], int]:
        """Map manually categorized rows to re-read items (same name, preferably same price)."""
        matched: dict[int, sqlite3.Row] = {}
        lost = 0
        for row in manual_rows:
            name = row["raw_name"].strip().lower()
            free = [i for i, it in enumerate(items) if i not in matched and it.raw_name.strip().lower() == name]
            if not free:
                lost += 1
                continue
            same_price = [i for i in free if abs(items[i].total_price - row["total_price"]) < 0.005]
            matched[(same_price or free)[0]] = row
        return matched, lost

    def _insert_items(self, conn: sqlite3.Connection, receipt_id: int, items: list[ParsedItem]) -> None:
        conn.executemany(
            """
            INSERT INTO receipt_items (
                receipt_id, raw_name, product_group, category,
                quantity, unit, unit_price, total_price,
                tax_class, is_deposit, is_discount, manual_override
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0)
            """,
            [
                (
                    receipt_id,
                    it.raw_name,
                    it.product_group,
                    it.category,
                    round(it.quantity, 3),
                    it.unit,
                    round(it.unit_price, 2),
                    round(it.total_price, 2),
                    it.tax_class,
                    1 if it.is_deposit else 0,
                    1 if it.is_discount else 0,
                )
                for it in items
            ],
        )

    def list_receipts(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
        merchant: str | None = None,
        search: str | None = None,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        clauses = ["1=1"]
        params: list[Any] = []
        if start_date:
            clauses.append("r.receipt_date >= ?")
            params.append(start_date)
        if end_date:
            clauses.append("r.receipt_date <= ?")
            params.append(end_date)
        if merchant:
            clauses.append("r.merchant = ?")
            params.append(merchant)
        if search:
            clauses.append(
                "(LOWER(r.merchant) LIKE ? OR LOWER(r.filename) LIKE ? OR EXISTS ("
                "SELECT 1 FROM receipt_items ri WHERE ri.receipt_id = r.id "
                "AND (LOWER(ri.raw_name) LIKE ? OR LOWER(ri.product_group) LIKE ? OR LOWER(ri.category) LIKE ?)))"
            )
            like = f"%{search.lower()}%"
            params.extend([like, like, like, like, like])

        sql = f"""
            SELECT r.*,
                   COUNT(ri.id) AS item_count,
                   ROUND(COALESCE(SUM(ri.total_price), 0), 2) AS items_sum
            FROM receipts r
            LEFT JOIN receipt_items ri ON ri.receipt_id = r.id
            WHERE {' AND '.join(clauses)}
            GROUP BY r.id
            ORDER BY r.receipt_date DESC, r.id DESC
            LIMIT ?
        """
        params.append(limit)
        with self.connect() as conn:
            rows = conn.execute(sql, params).fetchall()
            result = []
            for row in rows:
                d = dict(row)
                d["warnings"] = json.loads(d.pop("warnings_json") or "[]")
                d.pop("raw_text", None)
                result.append(d)
            return result

    def find_possible_duplicates(self) -> dict[int, list[dict[str, Any]]]:
        """Receipts with the same merchant, date and total, unless the user confirmed that they differ."""
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT a.id AS receipt_id, b.id, b.filename, b.receipt_time, b.source
                FROM receipts a
                JOIN receipts b ON b.receipt_date = a.receipt_date AND b.id != a.id
                    AND LOWER(b.merchant) = LOWER(a.merchant)
                    AND ABS(b.total_amount - a.total_amount) < 0.005
                WHERE a.total_amount > 0 AND NOT EXISTS (
                    SELECT 1 FROM confirmed_different c
                    WHERE c.receipt_a = MIN(a.id, b.id) AND c.receipt_b = MAX(a.id, b.id)
                )
                ORDER BY a.id, b.id
                """
            ).fetchall()
        result: dict[int, list[dict[str, Any]]] = {}
        for row in rows:
            other = dict(row)
            result.setdefault(other.pop("receipt_id"), []).append(other)
        return result

    def confirm_not_duplicate(self, receipt_id: int) -> int:
        """Remember that a receipt differs from all receipts it currently looks like."""
        others = self.find_possible_duplicates().get(receipt_id, [])
        with self.connect() as conn:
            conn.executemany(
                "INSERT OR IGNORE INTO confirmed_different (receipt_a, receipt_b) VALUES (?, ?)",
                [(min(receipt_id, o["id"]), max(receipt_id, o["id"])) for o in others],
            )
        return len(others)

    def get_receipt(self, receipt_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM receipts WHERE id = ?", (receipt_id,)).fetchone()
            if not row:
                return None
            d = dict(row)
            d["warnings"] = json.loads(d.pop("warnings_json") or "[]")
            items = conn.execute(
                "SELECT * FROM receipt_items WHERE receipt_id = ? ORDER BY id ASC",
                (receipt_id,),
            ).fetchall()
            d["items"] = [dict(i) for i in items]
            return d

    def update_receipt(
        self,
        receipt_id: int,
        merchant: str | None = None,
        receipt_date: str | None = None,
        total_amount: float | None = None,
    ) -> bool:
        updates = []
        params: list[Any] = []
        if merchant is not None:
            updates.append("merchant = ?")
            params.append(merchant.strip())
        if receipt_date is not None:
            updates.append("receipt_date = ?")
            params.append(receipt_date.strip())
        if total_amount is not None:
            updates.append("total_amount = ?")
            params.append(round(float(total_amount), 2))
        if not updates:
            return False
        updates.append("updated_at = ?")
        params.append(_utcnow())
        params.append(receipt_id)
        with self.connect() as conn:
            cur = conn.execute(f"UPDATE receipts SET {', '.join(updates)} WHERE id = ?", params)
            return cur.rowcount > 0

    def delete_receipt(self, receipt_id: int) -> str | None:
        with self.connect() as conn:
            row = conn.execute("SELECT pdf_path FROM receipts WHERE id = ?", (receipt_id,)).fetchone()
            if not row:
                return None
            pdf_path = row["pdf_path"]
            conn.execute("DELETE FROM receipts WHERE id = ?", (receipt_id,))
            return pdf_path

    # --- Items ---

    def update_item(
        self,
        item_id: int,
        product_group: str | None = None,
        category: str | None = None,
        quantity: float | None = None,
        total_price: float | None = None,
        raw_name: str | None = None,
        unit_price: float | None = None,
    ) -> dict[str, Any] | None:
        updates = ["manual_override = 1"]
        params: list[Any] = []
        if raw_name is not None:
            updates.append("raw_name = ?")
            params.append(raw_name.strip())
        if product_group is not None:
            updates.append("product_group = ?")
            params.append(product_group.strip())
        if category is not None:
            updates.append("category = ?")
            params.append(category.strip())
        if quantity is not None:
            updates.append("quantity = ?")
            params.append(round(float(quantity), 3))
        if unit_price is not None:
            updates.append("unit_price = ?")
            params.append(round(float(unit_price), 2))
        if total_price is not None:
            updates.append("total_price = ?")
            params.append(round(float(total_price), 2))
        params.append(item_id)
        with self.connect() as conn:
            conn.execute(f"UPDATE receipt_items SET {', '.join(updates)} WHERE id = ?", params)
            row = conn.execute("SELECT * FROM receipt_items WHERE id = ?", (item_id,)).fetchone()
            if row and row["quantity"] > 0:
                # The price history uses the unit price, so it must follow edits of quantity or total.
                # A printed unit price that still fits (within rounding) is kept.
                qty, total = row["quantity"], row["total_price"]
                if abs(qty * row["unit_price"] - total) > 0.01 + qty * 0.005:
                    conn.execute(
                        "UPDATE receipt_items SET unit_price = ? WHERE id = ?", (round(total / qty, 2), item_id)
                    )
                    row = conn.execute("SELECT * FROM receipt_items WHERE id = ?", (item_id,)).fetchone()
            if row:
                self._link_loyalty_discounts(conn, row["receipt_id"])
            return dict(row) if row else None

    def get_all_items_with_receipts(
        self,
        start_date: str | None = None,
        end_date: str | None = None,
        merchant: str | None = None,
        category: str | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["1=1"]
        params: list[Any] = []
        if start_date:
            clauses.append("r.receipt_date >= ?")
            params.append(start_date)
        if end_date:
            clauses.append("r.receipt_date <= ?")
            params.append(end_date)
        if merchant:
            clauses.append("r.merchant = ?")
            params.append(merchant)
        if category:
            clauses.append("ri.category = ?")
            params.append(category)

        sql = f"""
            SELECT ri.*,
                   r.merchant,
                   r.receipt_date,
                   r.receipt_time,
                   r.currency
            FROM receipt_items ri
            JOIN receipts r ON r.id = ri.receipt_id
            WHERE {' AND '.join(clauses)}
            ORDER BY r.receipt_date DESC, ri.id ASC
        """
        with self.connect() as conn:
            return [dict(r) for r in conn.execute(sql, params).fetchall()]

    # --- Custom rules ---

    def list_rules(self) -> list[CustomRule]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT id, pattern, match_type, category, product_group, priority "
                "FROM custom_rules ORDER BY priority DESC, id ASC"
            ).fetchall()
            return [
                CustomRule(
                    id=int(r["id"]),
                    pattern=r["pattern"],
                    match_type=r["match_type"],
                    category=r["category"],
                    product_group=r["product_group"],
                    priority=int(r["priority"]),
                )
                for r in rows
            ]

    def add_rule(
        self,
        pattern: str,
        category: str,
        product_group: str = "",
        match_type: str = "contains",
        priority: int = 100,
    ) -> int:
        pat = pattern.strip()
        cat = category.strip()
        grp = product_group.strip()
        with self.connect() as conn:
            existing = conn.execute(
                "SELECT id FROM custom_rules WHERE LOWER(pattern) = LOWER(?) AND match_type = ?",
                (pat, match_type),
            ).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE custom_rules
                    SET category = ?, product_group = ?, priority = ?
                    WHERE id = ?
                    """,
                    (cat, grp, int(priority), int(existing["id"])),
                )
                return int(existing["id"])
            cur = conn.execute(
                """
                INSERT INTO custom_rules (pattern, match_type, category, product_group, priority, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (pat, match_type, cat, grp, int(priority), _utcnow()),
            )
            return int(cur.lastrowid)

    def delete_rule(self, rule_id: int) -> bool:
        with self.connect() as conn:
            cur = conn.execute("DELETE FROM custom_rules WHERE id = ?", (rule_id,))
            return cur.rowcount > 0

    def recalculate_from_text(self) -> dict[str, Any]:
        """Take quantities and prices of all receipts from their stored text again, without AI.

        A receipt is changed only if the items read now add up exactly to its total. Categories, manual choices,
        merchant, date and total stay as they are.
        """
        from app.parser import parse_receipt_text

        stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        backup_path = self.db_path.with_suffix(f".before_recalc.{stamp}.db")
        backup = sqlite3.connect(str(backup_path))
        with self.connect() as conn:
            conn.backup(backup)
        backup.close()

        rules = self.list_rules()
        updated = 0
        unresolved: list[dict[str, Any]] = []
        with self.connect() as conn:
            for rec in conn.execute("SELECT * FROM receipts ORDER BY receipt_date DESC").fetchall():
                old = conn.execute(
                    "SELECT * FROM receipt_items WHERE receipt_id = ? ORDER BY id", (rec["id"],)
                ).fetchall()
                parsed = None
                for used_ocr in (False, True):
                    candidate = parse_receipt_text(rec["raw_text"] or "", custom_rules=rules, used_ocr=used_ocr)
                    items_sum = round(sum(i.total_price for i in candidate.items), 2)
                    if candidate.items and candidate.total_detected and items_sum == candidate.total_amount:
                        if items_sum == round(rec["total_amount"], 2):
                            parsed = candidate
                            break
                if parsed is None:
                    items_sum = round(sum(r["total_price"] for r in old), 2)
                    if abs(items_sum - rec["total_amount"]) > 0.005:
                        unresolved.append(
                            {
                                "id": rec["id"],
                                "merchant": rec["merchant"],
                                "receipt_date": rec["receipt_date"],
                                "total_amount": rec["total_amount"],
                                "items_sum": items_sum,
                            }
                        )
                    continue

                items, manual = self._with_previous_categories(parsed.items, old)
                # Without categories of discounts, which are assigned separately afterwards
                before = [
                    (r["quantity"], r["unit_price"], r["total_price"], r["is_discount"] or r["category"]) for r in old
                ]
                after = [
                    (
                        round(i.quantity, 3),
                        round(i.unit_price, 2),
                        round(i.total_price, 2),
                        int(i.is_discount) or i.category,
                    )
                    for i in items
                ]
                if before == after:
                    continue
                conn.execute("DELETE FROM receipt_items WHERE receipt_id = ?", (rec["id"],))
                self._insert_items(conn, rec["id"], items)
                ids = conn.execute(
                    "SELECT id FROM receipt_items WHERE receipt_id = ? ORDER BY id", (rec["id"],)
                ).fetchall()
                conn.executemany(
                    "UPDATE receipt_items SET manual_override = 1 WHERE id = ?", [(ids[i]["id"],) for i in manual]
                )
                warnings = [w for w in json.loads(rec["warnings_json"] or "[]") if "weich" not in w and "ergeben" not in w]
                conn.execute(
                    "UPDATE receipts SET confidence = ?, warnings_json = ?, updated_at = ? WHERE id = ?",
                    (
                        rec["confidence"] if warnings else 0.96,
                        json.dumps(warnings, ensure_ascii=False),
                        _utcnow(),
                        rec["id"],
                    ),
                )
                updated += 1
            self._link_loyalty_discounts(conn)
        if not updated:
            backup_path.unlink(missing_ok=True)
        return {"updated_count": updated, "unresolved": unresolved}

    @staticmethod
    def _with_previous_categories(
        items: list[ParsedItem], old: list[sqlite3.Row]
    ) -> tuple[list[ParsedItem], list[int]]:
        """Give re-read items the category and group of the stored item with the same name (in order)."""

        def key(name: str) -> str:
            return re.sub(r"^\d+\s+|[^\w]+", "", name.lower())

        free = list(old)
        result: list[ParsedItem] = []
        manual: list[int] = []
        for index, item in enumerate(items):
            close = difflib.get_close_matches(key(item.raw_name), [key(r["raw_name"]) for r in free], n=1, cutoff=0.8)
            row = next((r for r in free if close and key(r["raw_name"]) == close[0]), None)
            if row is not None:
                free.remove(row)
                if row["manual_override"] or not (item.is_deposit or item.is_discount):
                    item = replace(item, category=row["category"], product_group=row["product_group"])
                if row["manual_override"]:
                    manual.append(index)
            result.append(item)
        return result, manual

    @staticmethod
    def _memory_key(raw_name: str) -> str:
        return re.sub(r"\s+", " ", raw_name).strip(" *").lower()

    def _known_categories(
        self, conn: sqlite3.Connection, manual_only: bool = False, exclude_receipt: int | None = None
    ) -> dict[str, tuple[str, str]]:
        """How each item name was filed so far: the latest manual choice, otherwise the most frequent one."""
        rows = conn.execute(
            "SELECT raw_name, category, product_group, manual_override FROM receipt_items "
            "WHERE is_deposit = 0 AND is_discount = 0 AND receipt_id IS NOT ? ORDER BY id",
            (exclude_receipt,),
        ).fetchall()
        manual: dict[str, tuple[str, str]] = {}
        seen: dict[str, Counter[tuple[str, str]]] = {}
        for row in rows:
            key, value = self._memory_key(row["raw_name"]), (row["category"], row["product_group"])
            if row["manual_override"]:
                manual[key] = value
            elif row["category"] != "Sonstiges":
                seen.setdefault(key, Counter())[(value[0], unify_product_group(value[1], value[0]))] += 1
        if manual_only:
            return manual
        known: dict[str, tuple[str, str]] = {}
        for key, counts in seen.items():
            categories: Counter[str] = Counter()
            for (category, _group), count in counts.items():
                categories[category] += count
            best = categories.most_common(1)[0][0]
            known[key] = max((v for v in counts if v[0] == best), key=lambda v: counts[v])
        return {**known, **manual}

    def apply_known_categories(self, parsed: ParsedReceipt, exclude_receipt: int | None = None) -> ParsedReceipt:
        """File items like before, because the AI decides differently from receipt to receipt.

        Own rules and unambiguous names take precedence. Without AI only manual choices are remembered.
        """
        rules = self.list_rules()
        with self.connect() as conn:
            known = self._known_categories(
                conn, manual_only=not parsed.parser_used.startswith("hybrid:"), exclude_receipt=exclude_receipt
            )
        items = []
        for item in parsed.items:
            match = known.get(self._memory_key(item.raw_name))
            fixed = item.is_deposit or item.is_discount or match_custom_rule(item.raw_name, rules)
            if not fixed and not match_strong_rule(item.raw_name):
                if match:
                    item = replace(item, category=match[0], product_group=match[1])
                else:
                    item = replace(item, product_group=unify_product_group(item.product_group, item.category))
            items.append(item)
        return replace(parsed, items=items)

    def reapply_all_rules(self, include_manual_overrides: bool = False) -> int:
        rules = self.list_rules()
        updated = 0
        with self.connect() as conn:
            where = "" if include_manual_overrides else "WHERE ri.manual_override = 0"
            rows = conn.execute(
                "SELECT ri.id, ri.raw_name, ri.product_group, ri.category, ri.is_deposit, ri.is_discount, "
                "r.parser_used FROM receipt_items ri JOIN receipts r ON r.id = ri.receipt_id "
                f"{where}"
            ).fetchall()
            manual = self._known_categories(conn, manual_only=True)
            for r in rows:
                found = match_custom_rule(r["raw_name"], rules)
                if found is None and not (r["is_deposit"] or r["is_discount"]):
                    found = match_strong_rule(r["raw_name"]) or manual.get(self._memory_key(r["raw_name"]))
                if found is None:
                    if str(r["parser_used"]).startswith("hybrid:"):
                        # The general built-in rules know less than the AI did: use them only for items without
                        # a category and otherwise just unify the group name
                        found = (r["category"], unify_product_group(r["product_group"], r["category"]))
                        if r["category"] == "Sonstiges":
                            builtin = categorize_item(r["raw_name"])
                            found = builtin if builtin[0] != "Sonstiges" else found
                    else:
                        found = categorize_item(
                            r["raw_name"], is_deposit=bool(r["is_deposit"]), is_discount=bool(r["is_discount"])
                        )
                new_cat, new_grp = found
                if new_cat != r["category"] or new_grp != r["product_group"]:
                    conn.execute(
                        "UPDATE receipt_items SET category = ?, product_group = ? WHERE id = ?",
                        (new_cat, new_grp, r["id"]),
                    )
                    updated += 1
            self._link_loyalty_discounts(conn)
        return updated

    # --- Sync Logs ---

    def start_sync_log(self, trigger: str) -> int:
        with self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO sync_logs (started_at, trigger, status) VALUES (?, ?, 'running')",
                (_utcnow(), trigger),
            )
            return int(cur.lastrowid)

    def finish_sync_log(
        self,
        log_id: int,
        status: str,
        imap_found: int = 0,
        folder_found: int = 0,
        imported_count: int = 0,
        skipped_duplicates: int = 0,
        error_count: int = 0,
        message: str = "",
    ) -> None:
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE sync_logs
                SET finished_at = ?, status = ?, imap_found = ?, folder_found = ?,
                    imported_count = ?, skipped_duplicates = ?, error_count = ?, message = ?
                WHERE id = ?
                """,
                (
                    _utcnow(),
                    status,
                    imap_found,
                    folder_found,
                    imported_count,
                    skipped_duplicates,
                    error_count,
                    message,
                    log_id,
                ),
            )

    def list_sync_logs(self, limit: int = 25) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM sync_logs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]

    # --- UI Preferences ---

    def get_ui_preferences(self) -> dict[str, str]:
        with self.connect() as conn:
            rows = conn.execute("SELECT key, value FROM ui_preferences").fetchall()
            return {str(r["key"]): str(r["value"]) for r in rows}

    def save_ui_preferences(self, prefs: dict[str, str]) -> dict[str, str]:
        now = _utcnow()
        with self.connect() as conn:
            for key, value in prefs.items():
                conn.execute(
                    """
                    INSERT INTO ui_preferences (key, value, updated_at)
                    VALUES (?, ?, ?)
                    ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at
                    """,
                    (str(key), str(value), now),
                )
        return self.get_ui_preferences()
