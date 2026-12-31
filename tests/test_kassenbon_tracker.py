"""End-to-end and unit tests for Kassenbon Tracker (real PDF parsing, analytics, rules, API, HA sensors)."""

from __future__ import annotations

import importlib
import json
import os
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

# Add kassenbon_tracker to sys.path
ADDON_DIR = Path(__file__).resolve().parent.parent / "kassenbon_tracker"
if str(ADDON_DIR) not in sys.path:
    sys.path.insert(0, str(ADDON_DIR))


def build_minimal_pdf(lines: list[str]) -> bytes:
    """Create a real, standards-compliant single-page PDF containing the given text lines."""
    def _pdf_escape(s: str) -> str:
        # Use Latin-1 encodable characters for built-in Type1 Helvetica font
        return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")

    stream_lines = ["BT", "/F1 10 Tf", "40 780 Td", "14 TL"]
    for idx, line in enumerate(lines):
        esc = _pdf_escape(line)
        if idx == 0:
            stream_lines.append(f"({esc}) Tj")
        else:
            stream_lines.append(f"T* ({esc}) Tj")
    stream_lines.append("ET")
    stream_bytes = "\n".join(stream_lines).encode("latin-1", errors="replace")

    objects = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>\nendobj\n",
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Courier /Encoding /WinAnsiEncoding >>\nendobj\n",
        f"5 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
        + stream_bytes
        + b"\nendstream\nendobj\n",
    ]

    buf = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objects:
        offsets.append(len(buf))
        buf.extend(obj)

    xref_pos = len(buf)
    buf.extend(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    buf.extend(b"0000000000 65535 f \n")
    for off in offsets[1:]:
        buf.extend(f"{off:010d} 00000 n \n".encode("ascii"))

    buf.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode(
            "ascii"
        )
    )
    return bytes(buf)


def test_real_pdf_parsing_rewe_receipt():
    from app.parser import parse_pdf_receipt

    rewe_lines = [
        "REWE Markt GmbH",
        "Hauptstrasse 12, 80331 Muenchen",
        "Datum: 15.11.2026  Uhrzeit: 18:14",
        "----------------------------------------",
        "JA! H-VOLLMILCH 3,5% 1L           2,18 B",
        "  2 Stk x 1,09",
        "REWE BIO BANANEN                  1,89 B",
        "  0,790 kg x 2,39 EUR/kg",
        "KERRYGOLD ORIG. BUTTER            2,49 B",
        "GEROLSTEINER SPRUDEL 6X1,5L       4,99 A",
        "PFAND 6X0,25 EINWEG               1,50 A",
        "PFAND RUECKGABE                  -1,00 A",
        "PAYBACK COUPON RABATT            -1,50 B",
        "----------------------------------------",
        "SUMME EUR                        10,55",
        "EC-KARTE                         10,55",
    ]
    pdf_bytes = build_minimal_pdf(rewe_lines)
    parsed = parse_pdf_receipt(pdf_bytes, filename="rewe_ebon.pdf", ocr_enabled=False)

    assert parsed.merchant == "REWE"
    assert parsed.receipt_date == "2026-11-15"
    assert parsed.receipt_time == "18:14"
    assert parsed.total_amount == 10.55
    assert parsed.confidence >= 0.95
    assert len(parsed.items) == 7

    by_name = {i.raw_name: i for i in parsed.items}
    milk = by_name["JA! H-VOLLMILCH 3,5% 1L"]
    assert milk.category == "Milchprodukte & Eier"
    assert milk.product_group == "Milch"
    assert milk.quantity == 2.0
    assert milk.unit_price == 1.09
    assert milk.total_price == 2.18

    bananas = by_name["REWE BIO BANANEN"]
    assert bananas.category == "Obst & Gemüse"
    assert bananas.product_group == "Bananen"
    assert bananas.unit == "kg"
    assert pytest.approx(bananas.quantity, rel=1e-2) == 0.79

    deposit_ret = by_name["PFAND RUECKGABE"]
    assert deposit_ret.is_deposit is True
    assert deposit_ret.category == "Pfand & Leergut"
    assert deposit_ret.total_price == -1.00

    discount = by_name["PAYBACK COUPON RABATT"]
    assert discount.is_discount is True
    assert discount.category == "Rabatte & Coupons"
    assert discount.total_price == -1.50


def test_trailing_minus_and_multiline_item():
    from app.parser import parse_receipt_text

    lidl_text = """
    LIDL Dienstleistung GmbH
    10.10.2026 09:45
    MILBONA SKYR NATUR 500G
      2 x 1,49                       2,98 B
    LIDL PLUS RABATT                 0,50- B
    ZU ZAHLEN                        2,48
    """
    parsed = parse_receipt_text(lidl_text, filename="lidl.pdf")
    assert parsed.merchant == "LIDL"
    assert parsed.total_amount == 2.48
    assert len(parsed.items) == 2
    skyr = next(i for i in parsed.items if "SKYR" in i.raw_name)
    assert skyr.quantity == 2.0
    assert skyr.unit_price == 1.49
    assert skyr.total_price == 2.98
    rabatt = next(i for i in parsed.items if "RABATT" in i.raw_name)
    assert rabatt.total_price == -0.50
    assert rabatt.category == "Rabatte & Coupons"


def test_edeka_inline_qty_and_compound_categories():
    from app.parser import parse_receipt_text

    edeka_text = """
    EDEKA Markt
    19.12.2026 14:15
    jolea Handcreme                   0,99 A
    Bio E.Haferflocken 0,85 € x 2     1,70 B
    Bio E.Finn Brød 0,95 € x 2        1,90 B
    SUMME EUR                         4,59
    """
    parsed = parse_receipt_text(edeka_text, filename="edeka_app.pdf")
    assert parsed.merchant == "EDEKA"
    assert parsed.total_amount == 4.59
    assert parsed.confidence >= 0.95
    assert len(parsed.items) == 3

    creme = next(i for i in parsed.items if "Handcreme" in i.raw_name)
    assert creme.category == "Drogerie & Hygiene"

    oats = next(i for i in parsed.items if "Haferflocken" in i.raw_name)
    assert oats.quantity == 2.0
    assert oats.unit_price == 0.85
    assert oats.total_price == 1.70
    assert oats.category == "Grundnahrungsmittel & Konserven"

    bread = next(i for i in parsed.items if "Brød" in i.raw_name)
    assert bread.quantity == 2.0
    assert bread.unit_price == 0.95
    assert bread.category == "Backwaren & Brot"


def test_kaufland_not_misclassified_as_netto_due_to_vat_table():
    from app.parser import detect_merchant

    # Typical Kaufland eBon where the top logo is a graphic image (no "Kaufland" text in header)
    # and the VAT summary table contains "Netto" and "Brutto"
    kaufland_no_logo_text = """
    Musterstraße 10
    12345 Musterstadt
    Tel. 01234/56789
    K-CLASSIC VOLLMILCH 1L            1,09 B
    BANANEN                           1,49 B
    SUMME                             2,58
    Steuer %   Netto   MwSt   Brutto
    B  7,00%    2,41   0,17     2,58
    """
    assert detect_merchant(kaufland_no_logo_text, filename="bon_1234.pdf") == "Kaufland"
    assert detect_merchant(kaufland_no_logo_text, filename="Kaufland_2026-12-20.pdf") == "Kaufland"

    # Generic unknown receipt with VAT "Netto" column must NEVER be misclassified as Netto
    generic_with_vat = """
    Hofladen Meyer
    Kartoffeln 2kg                    3,00 B
    SUMME                             3,00
    Steuer     Netto   MwSt   Brutto
    7,0%        2,80   0,20     3,00
    """
    assert detect_merchant(generic_with_vat, filename="scan_001.pdf") != "Netto"

    # Real Netto Marken-Discount receipt must still be detected as Netto
    real_netto = """
    Netto Marken-Discount Stiftung & Co. KG
    Hauptstr. 5
    MILCH                             1,09 B
    SUMME                             1,09
    """
    assert detect_merchant(real_netto, filename="bon.pdf") == "Netto"


REWE_VAT_TEXT = """
REWE Markt GmbH
17.09.2026 18:14
BIO BANANEN                      1,89 B
KERRYGOLD BUTTER                24,62 B
SUMME EUR 26,51
Geg. Mastercard EUR 26,51
Steuer % Netto Steuer Brutto
B= 7,0% 23,81 2,70 26,51
Gesamtbetrag 23,81 2,70 26,51
"""


def test_total_is_gross_not_net_from_vat_table():
    from app.parser import detect_total, parse_receipt_text

    parsed = parse_receipt_text(REWE_VAT_TEXT)
    assert parsed.total_amount == 26.51
    assert parsed.confidence == 0.98

    # Without a SUMME line, the gross column of the VAT table is used, whatever the column order
    assert detect_total("Gesamtbetrag 23,81 2,70 26,51") == 26.51
    assert detect_total("Gesamtbetrag 26,51 23,81 2,70") == 26.51
    assert detect_total("Gesamtbetrag 19,00 % 2,94 0,56 3,50") == 3.50
    # The last ordinary total line still wins, also when the amount is on the next line
    assert detect_total("Zwischensumme 30,00\nSUMME EUR 26,51") == 26.51
    assert detect_total("SUMME EUR\n26,51") == 26.51
    assert detect_total("BANANEN 1,89 B") is None


def test_normalize_merchant():
    from app.parser import normalize_merchant

    for name in ("REWE", "REWE Markt", "REWE Markt GmbH", "REWE Radke oHG", " Rewe  Center "):
        assert normalize_merchant(name) == "REWE"
    assert normalize_merchant("ALDI SÜD") == "ALDI Süd"
    assert normalize_merchant("Bäckerei Schmidt") == "Bäckerei Schmidt"
    assert normalize_merchant("Hofladen  Meier") == "Hofladen Meier"
    assert normalize_merchant("") == ""


@pytest.mark.parametrize(
    ("base_url", "model", "expected"),
    [
        ("http://localhost:11434", "gemini-2.5-flash", ("https://api.openai.com/v1", "gpt-4o-mini")),
        ("http://localhost:11434/", "gpt-4o", ("https://api.openai.com/v1", "gpt-4o")),
        ("", "", ("https://api.openai.com/v1", "gpt-4o-mini")),
        ("https://api.openai.com", "gpt-4o", ("https://api.openai.com/v1", "gpt-4o")),
        ("http://192.168.1.50:1234/v1", "gemini-2.5-flash", ("http://192.168.1.50:1234/v1", "gemini-2.5-flash")),
        ("http://localhost:11434/v1", "llama3.2", ("http://localhost:11434/v1", "llama3.2")),
    ],
)
def test_openai_ignores_defaults_of_other_providers(monkeypatch, base_url, model, expected):
    import httpx

    from app import ai_enhancer
    from app.config import AppConfig
    from app.parser import parse_receipt_text

    sent = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append((str(request.url), json.loads(request.content)["model"]))
        content = {
            "merchant": "REWE Radke oHG",
            "receipt_date": "2026-09-17",
            "receipt_time": "28:99",
            "total_amount": 26.51,
            "items": [{"raw_name": "BIO BANANEN", "category": "Obst & Gemüse", "total_price": 26.51}],
        }
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(content)}}]})

    real_client = httpx.Client
    monkeypatch.setattr(
        ai_enhancer.httpx, "Client", lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw)
    )
    config = AppConfig(
        ai_provider="openai", ai_mode="always", ai_api_key="test", ai_base_url=base_url, ai_model=model
    )
    result = ai_enhancer.enhance_with_ai(config, parse_receipt_text(REWE_VAT_TEXT))
    assert sent == [(f"{expected[0]}/chat/completions", expected[1])]
    assert result.parser_used == "hybrid:openai"
    assert result.merchant == "REWE"
    assert result.receipt_time == "18:14"


REWE_QTY_TEXT = """
REWE Markt
EUR
TRINKGLAS KLEIN 20,95 A *
Treuerabatt -19,95 A
9 WEIZEN BROETCH 2,29 B
APFEL ROT 1,98 B
Handeingabe E-Bon 0,995 kg
PUMPKIN SPICE 11,07 B
3 Stk x 3,69
PFAND 0,48 EUR 0,48 A *
--------------------------------------
SUMME EUR 16,82
Geg. VISA EUR 16,82
Steuer % Netto Steuer Brutto
Gesamtbetrag 15,60 1,22 16,82
TSE-Start: 2026-09-24T07:20:58.000
24.09.2026 07:20 Bon-Nr.:1
"""


def test_rewe_items_with_star_flag_and_tse_time():
    from app.parser import parse_receipt_text

    parsed = parse_receipt_text(REWE_QTY_TEXT)
    assert parsed.receipt_time == "07:20"
    assert parsed.total_amount == 16.82
    assert parsed.confidence == 0.98
    assert [i.total_price for i in parsed.items] == [20.95, -19.95, 2.29, 1.98, 11.07, 0.48]


def test_ai_supplies_categories_but_not_prices_when_local_prices_add_up(monkeypatch):
    from app import ai_enhancer
    from app.categorizer import CustomRule
    from app.config import AppConfig
    from app.parser import parse_receipt_text

    wrong = {
        "merchant": "REWE",
        "receipt_date": "2026-09-24",
        "total_amount": 16.82,
        "items": [
            {"raw_name": "WEIZEN BROETCH", "category": "Backwaren & Brot", "product_group": "Brötchen",
             "quantity": 9, "unit_price": 2.29, "total_price": 20.61},
            {"raw_name": "PUMPKIN SPICE", "category": "Kaffee & Tee", "product_group": "Kaffee",
             "quantity": 11.07, "unit_price": 3.69, "total_price": 40.92},
        ],
    }
    monkeypatch.setattr(ai_enhancer, "_call_openai", lambda config, text: wrong)
    config = AppConfig(ai_provider="openai", ai_mode="always", ai_api_key="test")

    result = ai_enhancer.enhance_with_ai(config, parse_receipt_text(REWE_QTY_TEXT))
    by_name = {i.raw_name: i for i in result.items}
    assert round(sum(i.total_price for i in result.items), 2) == 16.82
    assert result.confidence == 0.96
    assert by_name["9 WEIZEN BROETCH"].category == "Backwaren & Brot"
    assert by_name["9 WEIZEN BROETCH"].total_price == 2.29
    assert (by_name["PUMPKIN SPICE"].category, by_name["PUMPKIN SPICE"].quantity) == ("Kaffee & Tee", 3.0)

    # Explicit user custom rules win over AI categories even during local-price merge
    rules = [CustomRule(id=1, pattern="9 weizen", match_type="contains", category="Süßwaren & Snacks", product_group="Mein Gebäck")]
    local_with_rule = parse_receipt_text(REWE_QTY_TEXT, custom_rules=rules)
    merged_with_rule = ai_enhancer.enhance_with_ai(config, local_with_rule, custom_rules=rules)
    merged_by_name = {i.raw_name: i for i in merged_with_rule.items}
    assert merged_by_name["9 WEIZEN BROETCH"].category == "Süßwaren & Snacks"
    assert merged_by_name["9 WEIZEN BROETCH"].product_group == "Mein Gebäck"

    # Printed prices are kept even if one item could not be read; the AI's numbers do not replace them
    broken = parse_receipt_text(REWE_QTY_TEXT.replace("APFEL ROT 1,98 B", "APFEL ROT"))
    kept = ai_enhancer.enhance_with_ai(config, broken)
    assert [i.total_price for i in kept.items] == [i.total_price for i in broken.items]
    assert "bitte Preise prüfen" in kept.warnings[-1]


def test_existing_merchants_are_merged_on_startup(tmp_path: Path):
    from app.database import Database
    from app.parser import ParsedReceipt

    db_path = tmp_path / "test.db"
    db = Database(db_path)
    ids = []
    for idx, name in enumerate(["REWE", "REWE Markt", "REWE Radke oHG", "Hofladen Meier"]):
        ids.append(
            db.save_receipt(
                ParsedReceipt(merchant=name, receipt_date="2026-09-17", total_amount=1.0),
                file_hash=str(idx),
                source="upload",
                filename="bon.pdf",
            )
        )
    migrated_db = Database(db_path)
    merchants = sorted(r["merchant"] for r in migrated_db.list_receipts())
    assert merchants == ["Hofladen Meier", "REWE", "REWE", "REWE"]

    # Manual merchant edits after the one-time migration must survive restarts
    migrated_db.update_receipt(ids[0], merchant="REWE Lieferservice")
    merchants_after_restart = sorted(r["merchant"] for r in Database(db_path).list_receipts())
    assert merchants_after_restart == ["Hofladen Meier", "REWE", "REWE", "REWE Lieferservice"]


def test_full_api_workflow_upload_analytics_rules_sensors(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("KT_WATCH_FOLDER", str(tmp_path / "watch"))
    monkeypatch.setenv("KT_ARCHIVE_FOLDER", str(tmp_path / "watch" / "archiv"))
    monkeypatch.setenv("KT_SCHEDULE_MODE", "manual")

    # Reload app.main cleanly with test DATA_DIR
    if "app.main" in sys.modules:
        del sys.modules["app.main"]
    main_mod = importlib.import_module("app.main")

    with TestClient(main_mod.app) as client:
        # 1. Health check & Ingress HTML
        assert client.get("/api/health").status_code == 200
        html_resp = client.get("/")
        assert html_resp.status_code == 200
        version = client.get("/api/health").json().get("version") or main_mod.__version__
        assert f'src="static/app.js?v={version}"' in html_resp.text  # Relative path for HA Ingress
        assert f'href="static/styles.css?v={version}"' in html_resp.text
        assert html_resp.headers["cache-control"] == "no-cache"
        assert client.get(f"/static/app.js?v={version}").status_code == 200

        # 2. Upload 2 real PDF receipts across 2 months
        pdf1 = build_minimal_pdf([
            "REWE Markt GmbH",
            "Datum: 05.10.2026 12:00",
            "JA! H-VOLLMILCH 3,5% 1L           1,00 B",
            "SPEZIAL ARTIKEL XYZ               4,00 A",
            "SUMME EUR                         5,00",
        ])
        pdf2 = build_minimal_pdf([
            "dm-drogerie markt",
            "Datum: 20.11.2026 14:30",
            "ELMEX ZAHNPASTA 75ML              3,50 A",
            "SPEZIAL ARTIKEL XYZ               4,50 A",
            "SUMME EUR                         8,00",
        ])

        up_resp = client.post(
            "/api/upload",
            files=[
                ("files", ("rewe_oct.pdf", pdf1, "application/pdf")),
                ("files", ("dm_nov.pdf", pdf2, "application/pdf")),
            ],
        )
        assert up_resp.status_code == 200
        up_data = up_resp.json()
        assert up_data["imported"] == 2
        assert up_data["duplicates"] == 0

        # 3. Duplicate upload protection
        dup_resp = client.post(
            "/api/upload",
            files=[("files", ("rewe_oct_copy.pdf", pdf1, "application/pdf"))],
        )
        assert dup_resp.json()["duplicates"] == 1
        assert dup_resp.json()["imported"] == 0

        # 4. Analytics (monthly, weekly, yearly averages)
        ana = client.get("/api/analytics?granularity=monthly").json()
        assert ana["kpis"]["total_spend"] == 13.0
        assert ana["kpis"]["receipt_count"] == 2
        assert ana["kpis"]["monthly_average"] == 6.5  # Oct + Nov = 2 months -> 13 / 2
        assert ana["kpis"]["yearly_average"] == 78.0  # projected 6.5 * 12
        assert ana["kpis"]["weekly_average"] > 0
        assert len(ana["timeline"]["points"]) == 2

        # Bought once each at two merchants: a price difference between shops is not a price trend
        xyz_prod = next(p for p in ana["products"] if "Spezial Artikel" in p["product_group"])
        assert xyz_prod["price_trend_pct"] is None
        assert len(xyz_prod["articles"]) == 2

        # 5. Learn custom rule from item update & verify retroactive application
        rec_list = client.get("/api/receipts").json()["receipts"]
        assert len(rec_list) == 2
        rec_detail = client.get(f"/api/receipts/{rec_list[0]['id']}").json()
        xyz_item = next(i for i in rec_detail["items"] if "SPEZIAL ARTIKEL XYZ" in i["raw_name"])

        patch_resp = client.patch(
            f"/api/items/{xyz_item['id']}",
            json={
                "category": "Kaffee & Tee",
                "product_group": "Spezialkaffee",
                "save_rule": True,
                "rule_pattern": "SPEZIAL ARTIKEL XYZ",
                "apply_to_existing": True,
            },
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["rule_id"] is not None
        assert patch_resp.json()["reapplied_count"] >= 1

        # Both receipts' XYZ items should now belong to "Kaffee & Tee" / "Spezialkaffee"
        ana_after = client.get("/api/analytics").json()
        coffee_cat = next(c for c in ana_after["categories"] if c["category"] == "Kaffee & Tee")
        assert coffee_cat["total"] == 8.5

        # 6. Watch folder sync test
        watch_dir = tmp_path / "watch"
        watch_dir.mkdir(parents=True, exist_ok=True)
        pdf3 = build_minimal_pdf([
            "EDEKA Center",
            "Datum: 25.11.2026 16:00",
            "BARILLA SPAGHETTI NO.5            1,99 B",
            "SUMME EUR                         1,99",
        ])
        (watch_dir / "edeka_nov.pdf").write_bytes(pdf3)
        sync_resp = client.post("/api/sync").json()
        assert sync_resp["sync"]["imported_count"] == 1

        # 7. HA sensors preview & CSV export
        status_data = client.get("/api/status").json()
        sensor_ids = {s["entity_id"] for s in status_data["sensors_preview"]}
        assert "sensor.kassenbon_ausgaben_monat" in sensor_ids
        assert "sensor.kassenbon_durchschnitt_woche" in sensor_ids
        assert "sensor.kassenbon_durchschnitt_monat" in sensor_ids
        assert "sensor.kassenbon_durchschnitt_jahr" in sensor_ids
        for s in status_data["sensors_preview"]:
            attrs = s["attributes"]
            if attrs.get("device_class") == "monetary":
                assert attrs.get("state_class") != "measurement"

        csv_resp = client.get("/api/export/csv")
        assert csv_resp.status_code == 200
        assert "Spezialkaffee" in csv_resp.text
        assert "EDEKA" in csv_resp.text

        # 8. Persistent UI preferences (timeframe & chart settings)
        prefs_default = client.get("/api/preferences").json()
        assert prefs_default["date_preset"] == "all"
        saved_prefs = client.put(
            "/api/preferences",
            json={
                "date_preset": "90d",
                "start_date": "",
                "end_date": "",
                "granularity": "weekly",
                "chart_mode": "stacked",
            },
        ).json()
        assert saved_prefs["date_preset"] == "90d"
        reloaded_prefs = client.get("/api/preferences").json()
        assert reloaded_prefs["date_preset"] == "90d"
        assert reloaded_prefs["granularity"] == "weekly"
        assert reloaded_prefs["chart_mode"] == "stacked"

        # 9. Samba PDF archive mirroring (grouped by year) & backfill endpoint
        archived_2026 = list((tmp_path / "watch" / "archiv" / "2026").glob("*.pdf"))
        assert len(archived_2026) == 3  # 2 uploads + 1 watch-folder sync
        # Re-running sync must skip the archive subfolder (not count archived PDFs as found)
        sync_again = client.post("/api/sync").json()
        assert sync_again["sync"]["folder"]["found"] == 1
        # Delete one archived file and verify backfill restores it
        archived_2026[0].unlink()
        bf = client.post("/api/archive/backfill").json()
        assert bf["copied"] == 1
        assert bf["skipped"] == 2


# --- 1.0.11 ---


def _receipt(items, parser_used="hybrid:openai", receipt_date="2026-12-01", total=None):
    from app.parser import ParsedItem, ParsedReceipt

    parsed = [ParsedItem(raw_name=n, product_group=g, category=c, unit_price=p, total_price=p) for n, g, c, p in items]
    return ParsedReceipt(
        merchant="REWE",
        receipt_date=receipt_date,
        total_amount=total if total is not None else sum(i.total_price for i in parsed),
        items=parsed,
        raw_text="x",
        parser_used=parser_used,
    )


def test_saving_a_rule_keeps_ai_categories(tmp_path: Path):
    from app.database import Database

    db = Database(tmp_path / "t.db")
    rid = db.save_receipt(
        _receipt([("XYZ KNUSPER", "Knusper", "Süßwaren & Snacks", 1.0), ("ABC DING", "Ding", "Sonstiges", 2.0)]),
        "h", "upload", "a.pdf",
    )
    db.add_rule(pattern="abc", category="Tierbedarf", product_group="Futter")
    assert db.reapply_all_rules() == 1
    assert [i["category"] for i in db.get_receipt(rid)["items"]] == ["Süßwaren & Snacks", "Tierbedarf"]


def test_reparse_keeps_manual_categories(tmp_path: Path):
    from app.database import Database

    db = Database(tmp_path / "t.db")
    rows = [("DING", "Ding", "Sonstiges", 1.0), ("DING", "Ding", "Sonstiges", 2.0), ("WEG", "Weg", "Sonstiges", 3.0)]
    rid = db.save_receipt(_receipt(rows), "h", "upload", "a.pdf")
    items = db.get_receipt(rid)["items"]
    db.update_item(items[1]["id"], category="Tierbedarf", product_group="Futter")
    db.update_item(items[2]["id"], category="Alkohol")
    db.replace_receipt_parse(rid, _receipt(rows[:2]))
    rec = db.get_receipt(rid)
    assert [(i["category"], i["manual_override"]) for i in rec["items"]] == [("Sonstiges", 0), ("Tierbedarf", 1)]
    assert any("1 manuelle" in w for w in rec["warnings"])


def test_ai_respects_regex_rules_and_local_categories():
    from app.ai_enhancer import _merge_ai_categories
    from app.categorizer import CustomRule

    local = _receipt([("MILCH", "Milch", "Milchprodukte & Eier", 1.0), ("ABC1", "A", "Tierbedarf", 1.0)]).items
    ai = _receipt([("MILCH", "Milch", "Sonstiges", 1.0), ("ABC1", "B", "Alkohol", 1.0)]).items
    merged = _merge_ai_categories(local, ai, [CustomRule(1, r"^abc\d", "regex", "Tierbedarf", "A")])
    assert [i.category for i in merged] == ["Milchprodukte & Eier", "Tierbedarf"]


def test_sensor_averages_ignore_old_sparse_period(tmp_path: Path):
    from datetime import date, timedelta

    from app.database import Database
    from app.ha_sensors import build_sensor_analytics

    db = Database(tmp_path / "t.db")
    today = date.today()
    row = [("DING", "Ding", "Sonstiges", 1.0)]
    db.save_receipt(_receipt(row, receipt_date=(today - timedelta(days=700)).isoformat(), total=10), "a", "upload", "a")
    db.save_receipt(_receipt(row, receipt_date=today.isoformat(), total=300), "b", "upload", "b")
    a = build_sensor_analytics(db)
    assert a["kpis"]["monthly_average"] == 300
    assert a["kpis"]["total_spend"] == 310


def test_unreadable_upload_is_reported_not_stored(tmp_path: Path, monkeypatch):
    from app import parser
    from app.config import AppConfig
    from app.database import Database
    from app.ingestion import ingest_pdf_bytes

    monkeypatch.setattr(parser, "_iter_ocr_texts", lambda _b: iter(()))
    db = Database(tmp_path / "t.db")
    res = ingest_pdf_bytes(db, AppConfig(data_dir=tmp_path), build_minimal_pdf([""]), "scan.pdf", "upload")
    assert res.status == "error" and db.list_receipts() == []


def test_unit_price_follows_manual_edits(tmp_path: Path):
    from app.database import Database

    db = Database(tmp_path / "t.db")
    rid = db.save_receipt(_receipt([("TABS", "Tabs", "Sonstiges", 6.7)]), "h", "upload", "a.pdf")
    item_id = db.get_receipt(rid)["items"][0]["id"]
    assert db.update_item(item_id, quantity=2)["unit_price"] == 3.35
    assert db.update_item(item_id, total_price=8.0)["unit_price"] == 4.0
    assert db.update_item(item_id, unit_price=3.0, total_price=6.0)["unit_price"] == 3.0
    # Weighed goods: the printed price per kg still fits and stays as it is
    with db.connect() as conn:
        conn.execute("UPDATE receipt_items SET quantity = 0.335, unit_price = 2.99, total_price = 1.0")
    assert db.update_item(item_id, category="Alkohol", quantity=0.335, total_price=1.0)["unit_price"] == 2.99


def test_misleading_names_have_fixed_categories():
    from app.categorizer import match_strong_rule

    for name in ("GR. DESSERT VAN", "GR. DESSERT DOUB", "GR. DESSERT STRA", "GD CHOCOLATE", "EHRM. GRAND DESSERT"):
        assert match_strong_rule(name) == ("Milchprodukte & Eier", "Milchdessert"), name
    assert match_strong_rule("MINI ZIMTOS") == ("Grundnahrungsmittel & Konserven", "Müsli & Cerealien")
    assert match_strong_rule("RUSSISCH BROT") == ("Süßwaren & Snacks", "Süßigkeiten & Kekse")
    for name in ("DESSERTSOSSE", "GR. BOHNEN", "ROGGENBROT", "MONTE+SCHOKOLIN"):
        assert match_strong_rule(name) is None, name


def test_same_item_is_filed_like_before(tmp_path: Path):
    from app.database import Database

    db = Database(tmp_path / "t.db")
    milk, sweets = "Milchprodukte & Eier", "Süßwaren & Snacks"
    for n, cat in enumerate((milk, milk, sweets, "Sonstiges")):
        db.save_receipt(_receipt([("*MONTE", "Dessert", cat, 1.0)]), f"h{n}", "upload", "a.pdf")
    new = _receipt([("MONTE", "Snack", sweets, 1.0), ("NEU", "Neu", sweets, 1.0)])
    assert [i.category for i in db.apply_known_categories(new).items] == [milk, sweets]

    # One manual correction outweighs any number of AI decisions, also when rules are re-applied
    db.update_item(db.get_receipt(1)["items"][0]["id"], category="Alkohol", product_group="X")
    assert db.apply_known_categories(new).items[0].category == "Alkohol"
    assert db.reapply_all_rules() == 3
    assert {db.get_receipt(i)["items"][0]["category"] for i in (1, 2, 3, 4)} == {"Alkohol"}

    # Own rules take precedence
    db.add_rule(pattern="monte", category="Tierbedarf")
    ruled = _receipt([("MONTE", "Y", "Tierbedarf", 1.0)])
    assert db.apply_known_categories(ruled).items[0].category == "Tierbedarf"


def test_app_stays_reachable_during_upload(tmp_path: Path, monkeypatch):
    import asyncio
    import time

    import httpx

    from app import main
    from app.ingestion import IngestResult

    def slow_ingest(**kwargs):
        time.sleep(1.0)  # OCR and AI take this long and longer
        return IngestResult(None, "error", kwargs["filename"], error="x")

    monkeypatch.setattr(main, "ingest_pdf_bytes", slow_ingest)

    async def run():
        transport = httpx.ASGITransport(app=main.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            upload = asyncio.create_task(client.post("/api/upload", files={"files": ("a.pdf", b"%PDF")}))
            await asyncio.sleep(0.2)
            assert (await client.get("/api/health")).status_code == 200
            assert not upload.done()  # answered while the upload was still running
            assert (await upload).json()["errors"] == 1

    asyncio.run(run())


def test_possible_duplicates_are_flagged_until_confirmed(tmp_path: Path, monkeypatch):
    from app import main
    from app.database import Database

    db = Database(tmp_path / "t.db")
    monkeypatch.setattr(main, "db", db)
    rows = [("DING", "Ding", "Sonstiges", 5.0)]
    a, b = (db.save_receipt(_receipt(rows), h, "upload", f"{h}.pdf") for h in ("a", "b"))
    db.save_receipt(_receipt(rows, receipt_date="2026-12-02"), "c", "upload", "c.pdf")
    db.save_receipt(_receipt(rows, total=5.01), "d", "upload", "d.pdf")
    assert {k: [o["id"] for o in v] for k, v in db.find_possible_duplicates().items()} == {a: [b], b: [a]}

    client = TestClient(main.app)
    assert client.get(f"/api/receipts/{b}").json()["possible_duplicates"][0]["filename"] == "a.pdf"
    assert client.post(f"/api/receipts/{b}/not-duplicate").json() == {"confirmed": 1}
    assert not any(r["possible_duplicates"] for r in client.get("/api/receipts").json()["receipts"])

    # A third identical receipt is reported again; deleting it leaves no trace
    third = db.save_receipt(_receipt(rows), "e", "upload", "e.pdf")
    assert sorted(db.find_possible_duplicates()) == [a, b, third]
    db.delete_receipt(third)
    assert db.find_possible_duplicates() == {}


def _freeze_today(monkeypatch, iso: str) -> None:
    from datetime import date

    from app import analytics, ha_sensors

    class FixedDate(date):
        @classmethod
        def today(cls):
            return cls.fromisoformat(iso)

    monkeypatch.setattr(analytics, "date", FixedDate)
    monkeypatch.setattr(ha_sensors, "date", FixedDate)


def test_averages_do_not_drop_at_turn_of_year(tmp_path: Path, monkeypatch):
    from app.database import Database
    from app.ha_sensors import build_sensor_analytics

    db = Database(tmp_path / "t.db")
    for month in range(1, 13):
        for day in (1, 15):
            iso = f"2026-{month:02d}-{day:02d}"
            db.save_receipt(_receipt([("D", "D", "Sonstiges", 150.0)], receipt_date=iso), iso, "upload", "a")
    _freeze_today(monkeypatch, "2026-12-31")
    assert build_sensor_analytics(db)["kpis"]["monthly_average"] == 300
    db.save_receipt(_receipt([("D", "D", "Sonstiges", 30.0)], receipt_date="2027-01-03"), "n", "upload", "a")
    _freeze_today(monkeypatch, "2027-01-03")
    kpis = build_sensor_analytics(db)["kpis"]
    assert 295 < kpis["monthly_average"] < 305
    assert 3540 < kpis["yearly_average"] < 3660


def test_running_month_is_compared_with_same_days(tmp_path: Path, monkeypatch):
    from app.analytics import build_dashboard_analytics
    from app.database import Database

    db = Database(tmp_path / "t.db")
    for iso, total in (("2026-11-03", 50), ("2026-11-20", 400), ("2026-12-02", 60)):
        db.save_receipt(_receipt([("D", "D", "Sonstiges", 1.0)], receipt_date=iso, total=total), iso, "upload", "a")
    _freeze_today(monkeypatch, "2026-12-05")
    kpis = build_dashboard_analytics(db)["kpis"]
    assert (kpis["previous_month_total"], kpis["previous_month_to_date"], kpis["month_over_month_pct"]) == (450, 50, 20)
    _freeze_today(monkeypatch, "2026-12-31")
    assert build_dashboard_analytics(db)["kpis"]["previous_month_to_date"] == 450


def test_price_trend_compares_the_same_article(tmp_path: Path):
    from app.analytics import build_dashboard_analytics
    from app.database import Database

    db = Database(tmp_path / "t.db")
    milk = "Milchprodukte & Eier"
    for n, rows in enumerate(([("*GOUDA", 2.0)], [("GOUDA", 2.2), ("MOZZARELLA", 0.8)])):
        items = [(name, "Käse", milk, price) for name, price in rows]
        db.save_receipt(_receipt(items, receipt_date=f"2026-12-0{n + 1}"), f"h{n}", "upload", "a.pdf")
    cheese = build_dashboard_analytics(db)["products"][0]
    assert cheese["price_trend_pct"] == 10.0  # not 2.00 -> 0.80
    assert [(a["name"], a["purchase_count"]) for a in cheese["articles"]] == [("GOUDA", 2), ("MOZZARELLA", 1)]


def test_product_groups_are_unified():
    from app.categorizer import unify_product_group as unify

    milk, grocery = "Milchprodukte & Eier", "Grundnahrungsmittel & Konserven"
    for name in ("Dessert", "Pudding & Dessert", "milchdessert", "Milchdessert"):
        assert unify(name, milk) == "Milchdessert"
    assert unify("Joghurt", milk) == "Joghurt & Quark"
    assert unify("Brot", "Backwaren & Brot") == "Brot & Toast"
    assert unify("Käse & Joghurt", milk) == "Käse & Joghurt"  # ambiguous: unchanged
    assert unify("Tomaten Passata", grocery) == "Tomaten Passata"  # vegetable group belongs to another category
    assert unify("Snacks", "Süßwaren & Snacks") == "Snacks"


@pytest.mark.parametrize(
    ("category", "names"),
    [
        ("Haushaltswaren & Geschirr", ["TRINKGLAS KLEIN", "WEISSWEINGLAS X2", "SERVIERPLATTE", "KINDERBESTECK", "AIRUP FLASCHE"]),
        ("Pflanzen & Blumen", ["ZWEIGE FORSYTHIA", "Z.WEIDENKAETZCHE", "WEIHN.STERN ROT", "REWE BW CHRYSAN", "NELKENSCHOEN"]),
        ("Freizeit, Spielzeug & Schreibwaren", ["FIFA MULTI PACK", "Zeitschrif.allg.", "PRESSEERZEUGNIS", "6ER PATRONEN BLA", "STICKERBOGEN FRI", "71890 FIGURES", "ALLESKLEBER O.L"]),
        ("Grundnahrungsmittel & Konserven", ["MAIS 370ML", "BACKKAKAO", "BIO CHIA SAAT", "HUMMUS PINIENKE", "SALATSAUCE", "CURRY MANGO SAUC", "KNOBL. SAUCE", "DESSERT SOSSE", "DELI BRUEHE", "CRISPY CHILI OIL", "MUSKATNUSS GANZ", "BIO SCHWARZKUEMM", "BOURB. VANILLE", "EXPR. BASM", "TORTENGUSS ROT", "GELB LENSMITTELF", "LEBENSMITTELFARB", "BIRCHER MUESLI", "MANDELN GEHOBELT"]),
        ("Milchprodukte & Eier", ["WHEY PROTEIN", "WHEY DARK COOK", "BIO-FASSBUT.SAUE", "*SAHNEJ.HIMBE PA", "GRIESSP. TRADIT", "GR. DESSERT VAN"]),
        ("Tiefkühl & Fertiggerichte", ["ROTES CURRY HAEH", "CREMISSIMO SOLER"]),
        ("Getränke Alkoholfrei", ["CC Z.KOF.EW4X1,5", "CC EW 2L PET", "MILDER MULTI-VIT", "AIRUP POD"]),
        ("Haushalt & Reinigung", ["ALL IN ONE 30TAB", "ALLZWECKTUECHER", "RPP TASCHE REWE"]),
        ("Backwaren & Brot", ["C&W Benjam.Torte", "TORTILLIAS", "G&G Mi.Windbeutel", "9 WEIZEN BROETCH", "KAISERBROETCHEN"]),
        ("Süßwaren & Snacks", ["EXTRA PROF. CITR", "KS WEIHNACHTSMAN", "ERDNUESSE GER", "TORTILLA CHIPS"]),
        ("Obst & Gemüse", ["SALAT SALATTRIO", "KNOBLAUCH FRISCH", "TOMATENSTR. MAR", "DILL-KRAEUTER"]),
        ("Alkohol", ["GRAF V.WACKERB", "WEISSWEIN QBA"]),
    ],
)  # fmt: skip
def test_real_abbreviated_names(category, names):
    from app.categorizer import categorize_item

    assert {n: categorize_item(n)[0] for n in names} == dict.fromkeys(names, category)


def test_loyalty_discount_counts_for_the_item_above(tmp_path: Path):
    from app.analytics import build_dashboard_analytics
    from app.database import Database
    from app.parser import parse_receipt_text

    db = Database(tmp_path / "t.db")
    text = "REWE\nTRINKGLAS KLEIN 20,95 A *\nTreuerabatt -19,95 A\nMILCH 1,00 B\nApp Gutschein -0,50 B\nSUMME EUR 1,50\n"
    rid = db.save_receipt(parse_receipt_text(text), "h", "upload", "a.pdf")

    def totals():
        return {c["category"]: c["total"] for c in build_dashboard_analytics(db)["categories"]}

    expected = {"Haushaltswaren & Geschirr": 1.0, "Milchprodukte & Eier": 1.0, "Rabatte & Coupons": -0.5}
    assert totals() == expected
    db.reapply_all_rules()
    assert totals() == expected
    assert db.recalculate_from_text()["updated_count"] == 0

    # The discount follows its item when the user changes the category
    db.update_item(db.get_receipt(rid)["items"][0]["id"], category="Sonstiges")
    assert totals()["Sonstiges"] == 1.0


def test_reapply_files_items_the_ai_left_open(tmp_path: Path):
    from app.database import Database

    db = Database(tmp_path / "t.db")
    rows = [("BACKKAKAO", "X", "Sonstiges", 1.0), ("OSTERN", "Y", "Sonstiges", 1.0), ("HUMMUS", "Z", "Tierbedarf", 1.0)]
    rid = db.save_receipt(_receipt(rows), "h", "upload", "a.pdf")
    db.reapply_all_rules()
    assert [i["category"] for i in db.get_receipt(rid)["items"]] == [
        "Grundnahrungsmittel & Konserven", "Sonstiges", "Tierbedarf"
    ]  # fmt: skip
