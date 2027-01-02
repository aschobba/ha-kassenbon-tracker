"""Photographed / scanned receipts: OCR preparation and "€" in front of prices (invented receipt data)."""

from __future__ import annotations

import io
import math
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "kassenbon_tracker"))

from app import parser  # noqa: E402

LINES = [
    ("ROSSMANN", ""),
    ("Mein Drogeriemarkt", ""),
    ("2X 4001234567893 SEIFE LAVENDEL €1,25", "€2,50 A"),
    ("4001234567909 ZAHNCREME MINT", "€3,99 A"),
    ("4001234567916 KUECHENROLLE", "€3,51 A"),
    ("Zwischensumme:", "€10,00"),
    ("Ihre Coupon-Ersparnis heute:", ""),
    ("9801234567895 10% COUPONAKTION", "€1,00"),
    ("Sie haben insgesamt €1,00 gespart!", ""),
    ("Summe", "€9,00"),
    ("Visa", "€9,00"),
    ("Start: 2026-11-05T09:12:44+01:00", ""),
]


def assert_receipt(r: parser.ParsedReceipt) -> None:
    assert (r.merchant, r.receipt_date, r.receipt_time, r.total_amount) == ("Rossmann", "2026-11-05", "09:12", 9.0)
    assert [(i.quantity, i.unit_price, i.total_price) for i in r.items] == [
        (2.0, 1.25, 2.5),
        (1.0, 3.99, 3.99),
        (1.0, 3.51, 3.51),
        (1.0, -1.0, -1.0),
    ]
    assert r.items[-1].is_discount
    assert r.warnings == []


def test_euro_sign_ean_unit_price_and_coupon():
    r = parser.parse_receipt_text("\n".join(f"{a} {b}".strip() for a, b in LINES))
    assert_receipt(r)
    assert [i.raw_name for i in r.items] == ["SEIFE LAVENDEL", "ZAHNCREME MINT", "KUECHENROLLE", "10% COUPONAKTION"]


def test_typical_ocr_misreads_are_corrected():
    text = """Mein Drogeriemarkt ROSSMANN
"3X 4001234567893 SEIFE LAVENDEL &1,25 6,50 A
4001234567909 ZAHNCREME MINT e3,99 4
4001234567916 KUECHENROLLE 63,51 A
Zwischensunnme: €10,00
Ihre Coupon-Ersparnis heute: ee.
9801234567895 10% COUPONAKTION €1,00
Sie haben insgesamt €1,00 gespart!
Summe €9, 00
05.11.26, 09:12
""".replace("6,50 A", "2,50 A")
    assert_receipt(parser.parse_receipt_text(text, used_ocr=True))


def test_price_is_not_repaired_without_exact_match():
    text = "ROSSMANN\nSEIFE 64,01 A\nZAHNCREME 3,49 A\nSumme 9,00\n"
    r = parser.parse_receipt_text(text, used_ocr=True)
    assert [i.total_price for i in r.items] == [64.01, 3.49]
    assert r.warnings


def reading(*lines: str) -> parser.ParsedReceipt:
    return parser.parse_receipt_text("ALDI\n" + "\n".join(lines), used_ocr=True)


def test_readings_with_different_errors_are_combined():
    readings = [
        reading("SEIFE 2,55 € 1", "GURKEN 1,11 € 1", "ZU ZAHLEN 9,00 €"),
        reading("SEIFE 2,50 € 1", "TOASTBROT 5,39 € 1", "ZU ZAHLEN 9,00 €"),
        reading("SEIFE 2,50 € 1", "GURKEN 1,11 € 1", "TOASTBROT 5,39 € 1", "ZU ZAHLEN 9,08 €"),
    ]
    r = parser._combine_readings(readings)
    assert [(i.raw_name, i.total_price) for i in r.items] == [("SEIFE", 2.5), ("GURKEN", 1.11), ("TOASTBROT", 5.39)]
    assert r.total_amount == 9.0
    assert r.warnings  # combined prices are always flagged


def test_one_misread_digit_is_corrected_with_the_total_and_quantity_line():
    lines = ("GURKEN 1,11 € 1", "5 x 0,25 €", "PFANDWERT 0,25 1,85 € 2", "ZU ZAHLEN 5,01 €")
    r = parser._combine_readings([reading(f"SEIFE {p} € 2", *lines) for p in ("2,55", "2,05", "2,55")], True)
    assert [(i.quantity, i.total_price) for i in r.items] == [(1.0, 2.65), (1.0, 1.11), (5.0, 1.25)]


def test_ambiguous_correction_is_rejected():
    # Either price could be the wrong one
    assert parser._combine_readings([reading("SEIFE 2,55 € 1", "GURKEN 1,15 € 1", "ZU ZAHLEN 3,80 €")] * 3, True) is None


def test_opening_hours_are_not_the_receipt_time():
    text = "ALDI\nMo.-Sa. 7:00 - 21:00 Uhr\nGURKEN 1,11 € 1\nZU ZAHLEN 1,11 €\nDatum 05.11.26 08:33 Uhr\n"
    assert parser.parse_receipt_text(text).receipt_time == "08:33"


@pytest.mark.skipif(not (shutil.which("tesseract") and shutil.which("pdftoppm")), reason="OCR tools not installed")
@pytest.mark.parametrize("curve", [0, 14])
def test_large_phone_scan_is_read(curve):
    """One PDF point per pixel (as in phone scans) and slightly curved text lines."""
    from PIL import Image, ImageDraw, ImageFont

    width, height = 1100, 3400
    img = Image.new("L", (width, height), 238)
    draw, font = ImageDraw.Draw(img), ImageFont.load_default(36)
    for n, (left, right) in enumerate(LINES):
        y = 200 + n * 60
        left, right = left.replace("€", ""), right.replace("€", "")  # the built-in font has no euro sign
        draw.text((50, y), left, font=font, fill=50)
        draw.text((width - 50, y), right, font=font, fill=50, anchor="ra")
    if curve:
        source, img = img, Image.new("L", img.size, 238)
        for x in range(width):
            dy = round(curve * math.sin(math.pi * x / width + 0.6))
            img.paste(source.crop((x, 0, x + 1, height)), (x, dy))
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "PDF", resolution=72)
    r = parser.parse_pdf_receipt(buf.getvalue())
    assert r.parser_used == "local+ocr"
    assert_receipt(r)


def test_ai_keeps_combined_scan_prices_and_hint(monkeypatch):
    from app import ai_enhancer
    from app.config import AppConfig

    local = parser._combine_readings(
        [
            reading("SEIFE 2,55 € 1", "GURKEN 1,11 € 1", "ZU ZAHLEN €9, 00"),
            reading("SEIFE 2,50 € 1", "TOASTBROT 5,39 € 1", "ZU ZAHLEN €9, 00"),
            reading("SEIFE 2,50 € 1", "GURKEN 1,11 € 1", "TOASTBROT 5,39 € 1", "ZU ZAHLEN 9,08 €"),
        ]
    )
    answer = {"total_amount": 9.0, "items": [{"raw_name": "SEIFE", "category": "Drogerie & Hygiene", "total_price": 2.55}]}
    monkeypatch.setattr(ai_enhancer, "_call_openai", lambda *_: answer)
    r = ai_enhancer.enhance_with_ai(AppConfig(ai_provider="openai", ai_api_key="x", ai_mode="always"), local)
    assert [i.total_price for i in r.items] == [2.5, 1.11, 5.39]
    assert r.warnings == local.warnings and r.confidence == local.confidence


def test_rossmann_scan_gets_drugstore_categories(monkeypatch):
    from app import ai_enhancer
    from app.config import AppConfig

    text = """ROSSMANN
4001234567893 MERIDOL ZB SANFT D €7,49 A
_ 2X 4068134184054 DOMOL HGR-TABS ECO €3,35 €6,70 A
4001234567909 ALOVETTE RC KUTÜ B €2,79 A
4001234567916 ALOUETTE KÜTU 8X64 €4,95 A
4001234567923 WATTEZEUG XY €1,00 A
Zwischensumme: €22,93
Ihre Coupon-Ersparnis heute:
9801234567895 10% COUPONAKTION €2,19
Summe €20,74
"""
    local = parser.parse_receipt_text(text, used_ocr=True)
    assert [(i.raw_name, i.quantity, i.total_price) for i in local.items][1] == ("DOMOL HGR-TABS ECO", 2.0, 6.7)

    def ai(name, group, category):
        return {"raw_name": name, "product_group": group, "category": category, "total_price": 1}

    answer = {"items": [
        ai("MERIDOL ZB SANFT D", "Zahnpflege", "Zahnpflege"),
        ai("ALOUETTE KÜTU 8X64", "Käse", "Milchprodukte & Eier"),
        ai("WATTEZEUGS XY", "Watte", "Drogerie"),
    ]}  # fmt: skip
    monkeypatch.setattr(ai_enhancer, "_call_openai", lambda *_: answer)
    r = ai_enhancer.enhance_with_ai(AppConfig(ai_provider="openai", ai_api_key="x", ai_mode="always"), local)
    assert [i.category for i in r.items] == [
        "Drogerie & Hygiene", "Haushalt & Reinigung", "Drogerie & Hygiene", "Drogerie & Hygiene",
        "Drogerie & Hygiene", "Rabatte & Coupons",
    ]  # fmt: skip
    assert r.total_amount == 20.74


ALDI_SCAN = """Da ALDI
Lübbener Straße 7, 15956 LUCKAU
Mo.-Sa, 7:00 - 21:00 Uhr
HAUSHALTSROLLEN 4X64 2,65 € Z
YOUCOOK FERTIGGERICHTE 3,7/9 € 1
CURRY PAULE CURRYW. IM 2,50 € 1
PRIL LIMITED EDITION 1,39 € 2
BAD REICHENHALLER ALPS 0,99 € 1
KELLOGGS CRUNCHY NUT 2,49 € 1
5 x 1,69 €
CC _ ZERO/LIGHT/KOFF,FRE 8,45 € 2
5 x 0,25 €
PFANDWERT 0,25 1,25 € 2
CHAMPIGNONS WEISS“ 400G 1,99 € ]
2x 1,19 €
EXPRESS-REIS NATUR 2,38 € 1
GRANA PADANO GER. 150G 3,39 € 1
HÄHNCHEN-MINIST.-0S, 5 5,49 € 1
0,509 kg x 5,98 €/kg
RÜCKEN V. SCHW. -05, K 3,04 € 1
GURKEN 1,11 € ]
HELA KETCHUP ‚ 300ML 1,29 € ]
PRINGLES 185G + 156 1,33 € ]
HEIDELBEEREN 125G 1,49 € 1
ZU ZAHLEN 45,02 €
Kartenzahlung
Datum 30.12.26 08:33 Uhr
KARTENZAHLUNG 45,02 €
MWST NETTO  MWST-BETRAG. BRUTTO
1 7,00% 29,23 2,05 31,28
2 19,00% 11,55 2,19 13,74
"""


def _aldi_ai_answer(monkeypatch):
    """What the AI really answered for this receipt: VAT codes as quantities, price per kg as price."""
    from app import ai_enhancer

    rows = [
        ("HAUSHALTSROLLEN 4X64", 1, 2.65), ("YOUCOOK FERTIGGERICHTE", 1, 3.7), ("CURRY PAULE CURRYW. IM", 1, 2.5),
        ("PRIL LIMITED EDITION", 2, 2.78), ("BAD REICHENHALLER ALPS", 1, 0.99), ("KELLOGGS CRUNCHY NUT", 1, 2.49),
        ("CC _ ZERO/LIGHT/KOFF,FRE", 2, 8.45), ("PFANDWERT", 2, 0.5), ("CHAMPIGNONS WEISS 400G", 1, 1.99),
        ("EXPRESS-REIS NATUR", 1, 2.38), ("GRANA PADANO GER. 150G", 1, 3.39), ("HÄHNCHEN-MINIST.-0S, 5", 1, 5.98),
        ("RÜCKEN V. SCHW. -05, K", 1, 3.04), ("GURKEN", 1, 1.11), ("HELA KETCHUP 300ML", 1, 1.29),
        ("PRINGLES 185G + 156", 1, 1.33), ("HEIDELBEEREN 125G", 1, 1.49),
    ]  # fmt: skip
    items = [{"raw_name": n, "quantity": q, "total_price": p, "category": "Sonstiges"} for n, q, p in rows]
    monkeypatch.setattr(ai_enhancer, "_call_openai", lambda *_: {"total_amount": 45.02, "items": items})


def _enhance(local):
    from app.ai_enhancer import enhance_with_ai
    from app.config import AppConfig

    return enhance_with_ai(AppConfig(ai_provider="openai", ai_api_key="x", ai_mode="always"), local)


ALDI_EXPECTED = {
    "PRIL LIMITED EDITION": (1, 1.39, 1.39),
    "CC _ ZERO/LIGHT/KOFF,FRE": (5, 1.69, 8.45),
    "PFANDWERT": (5, 0.25, 1.25),
    "EXPRESS-REIS NATUR": (2, 1.19, 2.38),
    "HÄHNCHEN-MINIST.-0S, 5": (1, 5.49, 5.49),
    "RÜCKEN V. SCHW. -05, K": (0.509, 5.98, 3.04),
}


def test_aldi_scan_is_read_completely(monkeypatch):
    local = parser.parse_receipt_text(ALDI_SCAN, used_ocr=True)
    assert len(local.items) == 17 and local.warnings == []
    _aldi_ai_answer(monkeypatch)
    r = _enhance(local)
    found = {i.raw_name: (i.quantity, i.unit_price, i.total_price) for i in r.items}
    assert {k: found[k] for k in ALDI_EXPECTED} == ALDI_EXPECTED
    assert round(sum(i.total_price for i in r.items), 2) == r.total_amount == 45.02
    assert r.warnings == []


def test_ai_only_adds_items_the_parser_missed(monkeypatch):
    local = parser.parse_receipt_text(ALDI_SCAN.replace("3,7/9 € 1", "3#79"), used_ocr=True)
    assert len(local.items) == 16
    _aldi_ai_answer(monkeypatch)
    r = _enhance(local)
    found = {i.raw_name: (i.quantity, i.unit_price, i.total_price) for i in r.items}
    assert {k: found[k] for k in ALDI_EXPECTED} == ALDI_EXPECTED
    assert [i.raw_name for i in r.items][:3] == [
        "HAUSHALTSROLLEN 4X64", "YOUCOOK FERTIGGERICHTE", "CURRY PAULE CURRYW. IM"
    ]  # fmt: skip
    assert r.warnings == ["Artikel ergeben 44,93 €, auf dem Bon stehen 45,02 €: bitte Preise prüfen."]


def test_correct_ai_prices_keep_quantities_from_the_receipt(monkeypatch):
    from app import ai_enhancer

    local = parser.parse_receipt_text("ALDI\n5 x 1,69 €\nCOLA 8,45 € 2\nMILCH 1#19 € 1\nZU ZAHLEN 9,64 €\n", used_ocr=True)
    items = [{"raw_name": "COLA", "quantity": 2, "total_price": 8.45}, {"raw_name": "MILCH", "total_price": 1.19}]
    monkeypatch.setattr(ai_enhancer, "_call_openai", lambda *_: {"items": items})
    r = _enhance(local)
    assert [(i.quantity, i.unit_price, i.total_price) for i in r.items] == [(5, 1.69, 8.45), (1, 1.19, 1.19)]
    assert r.warnings == []


REWE_WITH_DEPOSIT = """REWE Markt
EUR
GOUDA JUNG 3,79 B
TORTELLONI STEIN 2,79 B
CAESAR SALATS. 2,59 B
ORANGE BIO 2,99 B
AVOCADO BIO 2,58 B
2 Stk x 1,29
SALATGURKE 1,29 B
PAPRIKA ROT 2,49 B
BIO SUESSR-BUTT. 2,69 B
SL QUA. CR.STRA. 0,89 B
BIO MANGO LASSI 1,58 B
2 Stk x 0,79
FRUCHTJOGH.HIMB. 0,99 B
PFAND 0,15 EUR 0,15 B *
JOGHURT STRACCIA 0,99 B
PFAND 0,15 EUR 0,15 B *
MANDELBIENENSTIC 3,49 B
9 WEIZEN BROETCH 2,29 B
SPIRELLINUDELN 1,39 B
SPAGHETTI 1,39 B
NATRON 2,07 B
3 Stk x 0,69
MILKA BISCOFF 3,99 B
M&M S CRISPY 1,69 B
SHORTBREAD FING. 2,59 B
BISCUITS 1,49 B
CC Z.KOF.EW4X1,5 7,56 A
PFAND 1,00 EURO 1,00 A *
LEERG. MW V. ST -1,60 A *
20 Stk x 0,08
LEERG. MW V. ST -1,50 A *
--------------------------------------
SUMME EUR 51,81
Gesamtbetrag 47,91 3,90 51,81
"""

REWE_WITH_DISCOUNT_LIST = """REWE Markt
EUR
TRINKGLAS KLEIN 20,95 A *
Treuerabatt -19,95 A
MOZZARELLA 45% 1,70 B
2 Stk x 0,85
KAISERBROETCHEN 0,76 B
4 Stk x 0,19
ZWIEBEL ROT BIO 1,19 B
KNOBLAUCH BIO 1,19 B
RUCOLA BIO 1,19 B
TOMATE RISPE 2,49 B
SALATGURKE 0,98 B
2 Stk x 0,49
PAPRIKA ROT 2,19 B
JOGHURT GRIE.ART 2,19 B
HOT DOG WUERSTCH 2,79 B
AB BUD BEER 6,99 A
PFAND 0,48 EUR 0,48 A *
--------------------------------------
SUMME EUR 25,14
Gesamtbetrag 22,70 2,44 25,14
Deine zusätzlichen Vorteile heute:
Treuerabatt 19,95
Summe 19,95
"""


def test_rewe_returned_deposit_and_discount_list():
    r = parser.parse_receipt_text(REWE_WITH_DEPOSIT)
    assert r.warnings == [] and r.total_amount == 51.81
    returned = [i for i in r.items if i.raw_name.startswith("LEERG")]
    assert [(i.quantity, i.unit_price, i.total_price) for i in returned] == [(20, -0.08, -1.6), (1, -1.5, -1.5)]
    assert all(i.category == "Pfand & Leergut" and not i.is_discount for i in returned)
    assert [i.raw_name for i in r.items if i.total_price == 0.15] == ["PFAND", "PFAND"]

    r = parser.parse_receipt_text(REWE_WITH_DISCOUNT_LIST)
    assert r.warnings == [] and r.total_amount == 25.14


def test_recalculate_repairs_old_ai_numbers(tmp_path):
    from dataclasses import replace

    from app.database import Database

    db = Database(tmp_path / "t.db")
    good = parser.parse_receipt_text(REWE_WITH_DEPOSIT)
    items = [replace(i, category="Kaffee & Tee", product_group="G") for i in good.items]
    index = next(n for n, i in enumerate(items) if "WEIZEN" in i.raw_name)
    items[index] = replace(items[index], raw_name="WEIZEN BROETCH", quantity=9, total_price=20.61)  # old AI result
    broken = replace(good, items=items, parser_used="hybrid:openai", confidence=0.78)
    rid = db.save_receipt(broken, "h", "imap", "a.pdf")
    db.update_item(db.get_receipt(rid)["items"][index]["id"], category="Backwaren & Brot", product_group="Brötchen")
    unreadable = replace(broken, raw_text="REWE\nSUMME EUR 51,81")
    other = db.save_receipt(unreadable, "h2", "imap", "b.pdf")

    result = db.recalculate_from_text()
    assert result["updated_count"] == 1
    assert [(u["id"], u["items_sum"], u["total_amount"]) for u in result["unresolved"]] == [(other, 70.13, 51.81)]
    rec = db.get_receipt(rid)
    assert round(sum(i["total_price"] for i in rec["items"]), 2) == rec["total_amount"] == 51.81
    rolls = rec["items"][index]
    assert (rolls["quantity"], rolls["total_price"], rolls["category"], rolls["manual_override"]) == (
        1, 2.29, "Backwaren & Brot", 1,
    )  # fmt: skip
    assert rec["items"][0]["category"] == "Kaffee & Tee"
    assert db.recalculate_from_text()["updated_count"] == 0
    backups = list(tmp_path.glob("t.before_recalc.*.db"))
    assert len(backups) == 1  # state before the only run that changed something
    assert Database(backups[0]).get_receipt(rid)["items"][index]["total_price"] == 20.61


ROSSMANN_DASHES = """Mein Drogeriemarkt
— 4068134032966 FACELLE SCHUANGERS _ e8,99 A

4068134002358 ALOUETTE TOPA 4LG €7,75 A
Zwischensumme ! €16,74
Ihre Coupon-Ersparnis heute:; /

9823219340108 10% COUPONAKTION €1,67
Sie haben insgesamt €1,67 gespart!
Summe €15,07
A 198 €12,66 €2,41 €15,07
Total €12,66 €2,41 €15,07
UKST-3097 - Dirk Rossmann GmbH
Betrag 15,07 EUR
02.01.2027 14:47
"""

ALDI_SMALL = """0 ALDI
CELEBRATIONS 2,99 £ 1 |
BURGER MAULTASCHEN 1,69 € ]
gy ZAHLEN &s 4,68 €
Kartenzahlung
VISA
EUR 4,68
Datum 02.01.27 09:12 Uhr
KARTENZAHLUNG 4,65 €
MWST NETTO MWST-BETRAG BRUTTO
1 7,.00% 43 0,31 4,68
"""


def test_dashes_around_number_and_name_are_ignored():
    r = parser.parse_receipt_text(ROSSMANN_DASHES, used_ocr=True)
    assert [(i.raw_name, i.total_price, i.category) for i in r.items] == [
        ("FACELLE SCHUANGERS", 8.99, "Drogerie & Hygiene"),
        ("ALOUETTE TOPA 4LG", 7.75, "Drogerie & Hygiene"),
        ("10% COUPONAKTION", -1.67, "Rabatte & Coupons"),
    ]
    assert r.total_amount == 15.07 and r.warnings == []


def test_misread_total_is_corrected_by_card_slip_and_vat_table():
    misread = ALDI_SMALL.replace("gy ZAHLEN &s 4,68", "ZU ZAHLEN 4,65")
    for text in (ALDI_SMALL, misread):
        r = parser.parse_receipt_text(text, used_ocr=True)
        assert [(i.raw_name, i.total_price) for i in r.items] == [("CELEBRATIONS", 2.99), ("BURGER MAULTASCHEN", 1.69)]
        assert r.total_amount == 4.68 and r.warnings == []
    # Without a second printed confirmation the total stays, and even 3 cents are reported
    text = misread.replace("EUR 4,68", "").replace("0,31 4,68", "")
    r = parser.parse_receipt_text(text, used_ocr=True)
    assert r.total_amount == 4.65 and r.warnings


def test_same_scan_in_another_file_is_rejected(tmp_path, monkeypatch):
    from app import ingestion
    from app.config import AppConfig
    from app.database import Database

    parsed = parser.parse_receipt_text(ROSSMANN_DASHES, used_ocr=True)
    monkeypatch.setattr(ingestion, "parse_pdf_receipt", lambda **_: parsed)
    db, config = Database(tmp_path / "t.db"), AppConfig(data_dir=tmp_path)
    first = ingestion.ingest_pdf_bytes(db, config, b"one", "a.pdf", "upload")
    second = ingestion.ingest_pdf_bytes(db, config, b"two", "b.pdf", "upload")
    same_file = ingestion.ingest_pdf_bytes(db, config, b"one", "c.pdf", "upload")
    assert first.status == "imported" and first.receipt_date == "2027-01-02"
    for again in (second, same_file):
        assert (again.status, again.receipt_id, again.receipt_date) == ("duplicate", first.receipt_id, "2027-01-02")
    assert len(db.list_receipts()) == 1
