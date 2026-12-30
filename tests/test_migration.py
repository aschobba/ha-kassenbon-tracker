"""Takeover of receipts from the backup of another installation."""

from __future__ import annotations

import io
import sys
import tarfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "kassenbon_tracker"))

from app.database import Database  # noqa: E402
from app.migration import import_backup  # noqa: E402
from app.parser import ParsedItem, ParsedReceipt  # noqa: E402


def _old_installation(root: Path) -> Path:
    data = root / "old" / "data"
    (data / "pdfs").mkdir(parents=True)
    (data / "pdfs" / "a.pdf").write_bytes(b"%PDF")
    (data / "options.json").write_text('{"imap_password": "x"}')
    db = Database(data / "kassenbon_tracker.db")
    rid = db.save_receipt(
        ParsedReceipt("REWE", "2026-12-01", total_amount=1.0, items=[ParsedItem("DING", "Ding", "Sonstiges")]),
        "h", "imap", "a.pdf", pdf_path="/data/pdfs/a.pdf",
    )
    db.update_item(db.get_receipt(rid)["items"][0]["id"], category="Tierbedarf")
    db.add_rule(pattern="abc", category="Tierbedarf")
    return data


def _backup(root: Path, data: Path, nested: bool) -> Path:
    share = root / "share"
    share.mkdir()
    inner = root / "f7930b11_kassenbon_tracker.tar.gz"
    with tarfile.open(inner, "w:gz") as tar:
        tar.add(data, arcname="data")
        evil = tarfile.TarInfo("data/pdfs/../../../evil.txt")
        evil.size = 1
        tar.addfile(evil, io.BytesIO(b"x"))
    if not nested:
        return inner.rename(share / inner.name)
    with tarfile.open(share / "backup.tar", "w") as tar:
        tar.add(inner, arcname="./f7930b11_kassenbon_tracker.tar.gz")
    return share / "backup.tar"


@pytest.mark.parametrize("nested", [True, False])
def test_backup_is_taken_over_once(tmp_path: Path, nested: bool):
    backup = _backup(tmp_path, _old_installation(tmp_path), nested)
    new = tmp_path / "new"
    new.mkdir()
    Database(new / "kassenbon_tracker.db")  # already started once, still empty
    assert import_backup(new, backup.parent) == 1
    db = Database(new / "kassenbon_tracker.db")
    item = db.get_receipt(1)["items"][0]
    assert (item["category"], item["manual_override"]) == ("Tierbedarf", 1)
    assert len(db.list_rules()) == 1
    assert (new / "pdfs" / "a.pdf").read_bytes() == b"%PDF"
    assert sorted(p.name for p in new.iterdir()) == ["kassenbon_tracker.db", "pdfs"]
    assert not backup.exists() and import_backup(new, backup.parent) == 0


def test_existing_receipts_are_never_overwritten(tmp_path: Path):
    data = _old_installation(tmp_path)
    backup = _backup(tmp_path, data, True)
    before = (data / "kassenbon_tracker.db").read_bytes()
    assert import_backup(data, backup.parent) == 0
    assert (data / "kassenbon_tracker.db").read_bytes() == before and backup.exists()


def test_unreadable_backup_changes_nothing(tmp_path: Path):
    share, new = tmp_path / "share", tmp_path / "new"
    share.mkdir(), new.mkdir()
    (share / "encrypted.tar").write_bytes(b"SecureTar" * 500)
    assert import_backup(new, share) == 0
    assert list(new.iterdir()) == []
