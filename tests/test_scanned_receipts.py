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
