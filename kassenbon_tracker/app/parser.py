"""German PDF receipt parser with pdfplumber layout extraction and optional Tesseract OCR."""

from __future__ import annotations

import difflib
import io
import logging
import re
import shutil
import statistics
import subprocess
import tempfile
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from pathlib import Path
from typing import Iterable, Iterator

from app.categorizer import CustomRule, categorize_item

logger = logging.getLogger(__name__)


@dataclass
class ParsedItem:
    raw_name: str
    product_group: str
    category: str
    quantity: float = 1.0
    unit: str = "Stk"
    unit_price: float = 0.0
    total_price: float = 0.0
    tax_class: str = ""
    is_deposit: bool = False
    is_discount: bool = False
    # Price according to a preceding quantity line ("5 x 0,25 €") if it contradicts the price read for the item
    quantity_hint: tuple[float, str, float] | None = None


@dataclass
class ParsedReceipt:
    merchant: str
    receipt_date: str  # YYYY-MM-DD
    receipt_time: str = ""
    total_amount: float = 0.0
    currency: str = "EUR"
    items: list[ParsedItem] = field(default_factory=list)
    raw_text: str = ""
    parser_used: str = "local"
    confidence: float = 0.0
    warnings: list[str] = field(default_factory=list)
    total_detected: bool = False  # total was printed on the receipt, not calculated from the items


# Merchant recognition patterns (regex -> canonical display name)
# Note: bare "netto" is intentionally NOT here because German VAT tables always contain "Netto / Brutto".
MERCHANT_PATTERNS: list[tuple[str, str]] = [
    (r"\brewe\b", "REWE"),
    (r"\bedeka\b|\be[- ]?center\b|\be[- ]?neukauf\b", "EDEKA"),
    (r"\blidl\b", "LIDL"),
    (r"\baldi\s*s[üu]d\b", "ALDI Süd"),
    (r"\baldi\s*nord\b", "ALDI Nord"),
    (r"\baldi\b", "ALDI"),
    (r"\bkaufland\b", "Kaufland"),
    (r"\bnetto\s*marken[- ]?discount\b|\bnetto\s+marken\b|\bnetto\s+aps\b|\bnetto[- ]?online\.de\b|\bwww\.netto\b", "Netto"),
    (r"\bpenny\b", "PENNY"),
    (r"\bdm[- ]?drogerie\b|\bdm\s+markt\b|\bwww\.dm\.de\b", "dm"),
    (r"\brossmann\b", "Rossmann"),
    (r"\bm[üu]ller\s*(drogerie|handels|ltd)\b", "Müller"),
    (r"\btegut\b", "tegut"),
    (r"\bglobus\b", "Globus"),
    (r"\bnorma\b", "NORMA"),
    (r"\balnatura\b", "Alnatura"),
    (r"\bdenn'?s\b", "denn's Biomarkt"),
    (r"\bbio\s*company\b", "BIO COMPANY"),
    (r"\bmetro\b", "METRO"),
    (r"\bhit\s*markt\b|\bhit\s*handels\b", "HIT"),
    (r"\bikea\b", "IKEA"),
    (r"\bbauhaus\b", "BAUHAUS"),
    (r"\bobi\b", "OBI"),
    (r"\bhornbach\b", "HORNBACH"),
    (r"\btoom\b", "toom"),
    (r"\bfressnapf\b", "Fressnapf"),
    (r"\bapotheke\b", "Apotheke"),
    (r"\bb[äa]ckerei\b", "Bäckerei"),
]

# Generic shop types: useful for detection, but too broad to replace a specific name such as "Bäckerei Schmidt"
GENERIC_MERCHANTS = {"Apotheke", "Bäckerei"}

# Exclusive store private-label / loyalty signals used as fallback when a receipt's logo is an image
PRIVATE_LABEL_MERCHANT_PATTERNS: list[tuple[str, str]] = [
    (r"\bk[- ]?classic\b|\bk[- ]?bio\b|\bk[- ]?purland\b|\bk[- ]?faves\b|\bk[- ]?take\s*it\s*veggie\b|\bk[- ]?card\b", "Kaufland"),
    (r"\bja!\b|\brewe\s*beste\s*wahl\b|\brewe\s*feine\s*welt\b", "REWE"),
    (r"\bgut\s*&\s*g[üu]nstig\b|\bg&g\b|\bedeka\s*bio\b", "EDEKA"),
    (r"\bmilbona\b|\blidl\s*plus\b|\bsolevita\b|\bfreeway\b|\bcien\b", "LIDL"),
    (r"\bbalea\b|\bdenkmit\b|\bdm\s*bio\b|\bsanft\s*&\s*sicher\b", "dm"),
    (r"\bisana\b|\bdomol\b|\benerbio\b|\balterra\b", "Rossmann"),
    (r"\bmilsani\b|\btandil\b|\brio\s*d'oro\b|\bgut\s*drei\s*eichen\b", "ALDI"),
]

# Header-only Netto check (must NOT be on a VAT/tax line containing Brutto/MwSt/Steuer/%)
HEADER_NETTO_RE = re.compile(r"(?i)^\s*netto(?:\s+(?:markt|filiale|discount))?\s*$")
VAT_CONTEXT_RE = re.compile(r"(?i)\b(brutto|mwst|ust|steuer|summe|betrag|eur)\b|%")

# Lines that indicate summary / payment / metadata rather than purchased items
NON_ITEM_PATTERNS = re.compile(
    r"(?i)^(?:"
    r".*\b(?:summe|gesamt(?:betrag|summe)?|zu\s+zahlen|endbetrag|rechnungsbetrag|zwischensumme|"
    r"subtotal|total|bar(?:zahlung)?|gegeben|r[üu]ckgeld|wechselgeld|ec[- ]?karte|girocard|"
    r"kartenzahlung|visa|mastercard|maestro|debit|credit|apple\s*pay|google\s*pay|"
    r"mwst|ust[- ]?id|steuer|netto|brutto|umsatzsteuer|beleg[- ]?nr|bon[- ]?nr|kassen[- ]?nr|"
    r"tse[- ]?|signatur|seriennummer|transaktion|pr[üu]fwert|vielen\s+dank|auf\s+wiedersehen|"
    r"payback\s*punkte|punkte\s*(?:alt|neu|basis|extra)|gespart|ihr\s*vorteil|anzahl\s*artikel|"
    r"posten|positionen|kassierer|bediener|filiale|markt[- ]?nr|tel\.|telefon|ust\.|uid|"
    r"uhrzeit|datum|kundenbeleg|h[äa]ndlerbeleg|autorisierung|genehmigungsnr|terminal|"
    r"iban|bic|sepa|lastschrift|kontaktlos|pin\s+ok|zahlung\s+erfolgt)\b.*"
    r"|^[A-D12]\s+\d{1,2}[.,]\d{1,2}\s*%.*"
    r"|^\d{1,2}[.,]\d\s*%\s+.*"
    r"|^[=\-*_~#]{3,}$"
    r")$"
)

# Stop parsing items once total / payment section starts
SECTION_END_PATTERNS = re.compile(
    r"(?i)^\s*(?:summe|gesamt(?:betrag|summe)?|zu\s+zahlen|endbetrag|total|geg\.\s*bar|barzahlung|ec-karte|girocard)\b"
)

# German price at end of line: optional leading minus, digits, comma/dot, 2 decimals, optional trailing minus, optional tax flag
PRICE_LINE_RE = re.compile(
    r"^(?P<name>.+?)\s+(?P<sign>-)?(?P<amount>\d{1,4}[.,]\d{2})(?P<trail_minus>-)?(?:\s*(?P<eur>€|EUR))?(?:\s+(?P<tax>[A-D12*]{1,2})(?:\s+\*)?)?\s*$"
)

# Standalone quantity / weight detail lines:
# e.g. "2 Stk x 1,49" | "3 x 0,99 EUR" | "0,642 kg x 2,99 EUR/kg" | "2 * 1,29"
QTY_DETAIL_RE = re.compile(
    r"^\s*(?P<qty>\d+(?:[.,]\d+)?)\s*(?P<unit>kg|g|l|ml|stk\.?|st\.?|x|\*)?\s*[xX\*]\s*(?P<unit_price>\d{1,4}[.,]\d{2,3})\s*(?:€|EUR)?(?:/(?P<per_unit>kg|g|l|stk))?(?:\s+(?P<line_total>-?\d{1,4}[.,]\d{2}-?)(?:\s+[A-D12*]{1,2}(?:\s+\*)?)?)?\s*$",
    re.IGNORECASE,
)

# Inline quantity prefix on item name: "2x BANANEN", "3 x MILCH"
INLINE_QTY_RE = re.compile(r"^(?P<qty>\d+)\s*[xX\*]\s+(?P<rest>.+)$")

# Inline EDEKA App suffix before total price: "Bio E.Haferflocken 0,85 € x 2"
INLINE_UNIT_QTY_SUFFIX_RE = re.compile(
    r"^(?P<rest>.+?)\s*(?P<unit_price>\d{1,4}[.,]\d{2})\s*(?:€|EUR)\s*[xX\*]\s*(?P<qty>\d+(?:[.,]\d+)?)\s*$"
)

# Total extraction patterns
TOTAL_LINE_RE = re.compile(
    r"(?i)(?:summe|gesamt(?:betrag|summe)?|zu\s+zahlen|endbetrag|total)(?:\s+(?:eur|€))?\s*[:.]?\s*(?P<amount>\d{1,5}[.,]\d{2})\s*(?:€|EUR)?\b"
)

AMOUNT_RE = re.compile(r"(?<![\d.,])\d{1,5}[.,]\d{2}(?![\d.,]|\s*%)")

# Date patterns
DATE_DMY_RE = re.compile(r"\b(?P<d>[0-3]?\d)\.(?P<m>[01]?\d)\.(?P<y>20\d{2}|\d{2})\b")
DATE_YMD_RE = re.compile(r"\b(?P<y>20\d{2})-(?P<m>[01]\d)-(?P<d>[0-3]\d)(?!\d)")
# No \b in front: it would skip the hour in "T07:20:58" and read 20:58 instead
# "+" is excluded because "+01:00" in TSE timestamps is the UTC offset, not a time of day
TIME_RE = re.compile(r"(?<![\d:+])(?P<h>[01]\d|2[0-3]):(?P<m>[0-5]\d)(?::\d{2})?(?!\d)")

DEPOSIT_RE = re.compile(r"(?i)\b(pfand(?:wert)?|leergut|leerg|einwegpfand|mehrwegpfand|dpg)\b")
DISCOUNT_RE = re.compile(r"(?i)\b(rabatt|coupon|aktion|nachlass|sofortrabatt|lidl\s*plus|preisvorteil|gutschein)\b")


# Currency symbol directly in front of a price: "€6,70" (Rossmann)
LEADING_EURO_RE = re.compile(r"(?<!\S)(-?)€(?=-?\d{1,4}[.,]\d{2}(?!\d))")
# The same symbol as commonly misread by Tesseract: "e2,19", "&4,95", "«2,19"
OCR_LEADING_EURO_RE = re.compile(r"(?<!\S)(?:€[eE&]|[eE&«<©@£])(?=\d{1,4},\d{2}(?!\d))")
# "19, 74" -> "19,74"
OCR_SPLIT_DECIMALS_RE = re.compile(r"(?<=\d), (?=\d{2}(?!\d))")
# VAT flag "A" read as a digit or glued to the price: "7,49 4", "4,954", "6,70A", "6,70. A"
OCR_TAX_FLAG_RE = re.compile(r"(?<=\d,\d{2})(?:\s+[49]|4|A|\.\s*A)$")
# VAT flag "1" (ALDI) misread or glued to the euro sign: "2,49 € ]", "1,29 € I", "2,5081"
OCR_TAX_ONE_RE = re.compile(r"(?<=\d,\d{2})(?:\s*[€£]\s*[\]\[|Il!1]|\s*81)$")
# Misread total line: "gy ZAHLEN &s 4,68 €" -> "ZU ZAHLEN 4,68 €"
OCR_TO_PAY_RE = re.compile(r"^\W*\w{0,3}\W*ZAHLEN\b\D{0,5}(?=\d{1,5},\d{2}(?!\d))")
# VAT flag "2" (ALDI) misread: "2,65 € Z"
OCR_TAX_TWO_RE = re.compile(r"(?<=\d,\d{2})\s*[€£]\s*[Zz]$")
# Speck inside the decimals: "3,7/9 €" -> "3,79 €"
OCR_SPECK_IN_DECIMALS_RE = re.compile(r"(?<=\d,\d)[/\\|'’`.](?=\d\s*€)")
# Article number (EAN/GTIN) in front of the item name, optionally after a quantity: "2X 4001234567890 NAME"
LEADING_EAN_RE = re.compile(r"^(?P<qty>\d{1,2}\s*[xX]\s+)?(?:\d{3}\s?\d{9,10}|\d{8})\s+(?=.*[^\W\d_]{2})")
# Quantity in front and unit price behind the name: "2X NAME 3,35" (+ line total). The digit of the quantity
# is optional because OCR may lose it; the quantity is then derived from the two prices.
QTY_AND_UNIT_PRICE_RE = re.compile(
    r"^\d{0,2}\s*[xX]\s+(?:(?:\d{3}\s?\d{9,10}|\d{8})\s+)?(?P<rest>.+?)\s+(?P<unit_price>\d{1,4}[.,]\d{2})$"
)
# Header of a block that lists savings as positive amounts
COUPON_SECTION_RE = re.compile(r"(?i)\b[cl]oup\w{1,3}-?\s*ersparnis\b(?!.*\d[.,]\d{2})")
SAVINGS_RE = re.compile(r"(?i)\bgespart\b|\bersparnis\b")
COUPON_NAME_RE = re.compile(r"(?i)coupon|rabatt")


def _is_subtotal_line(line: str) -> bool:
    """Recognize "Zwischensumme" even with OCR errors such as "Zwischensunnme"."""
    word = re.split(r"[\s:]", line.strip(), maxsplit=1)[0].lower()
    return difflib.SequenceMatcher(None, word, "zwischensumme").ratio() >= 0.8


def _normalize_line(line: str, used_ocr: bool) -> str:
    if used_ocr:
        line = OCR_LEADING_EURO_RE.sub("", line)
        line = re.sub(r"^[\"'`´“”„‘’|,.*_~\s]*(?:[—–]\s*)*", "", line)
        line = re.sub(r"\s+[_—–|~]+(?=\s+-?€?\d{1,4},\d{2}(?!\d))", "", line)  # specks between name and price
        line = re.sub(r"(?<=[\d€])\s+[_;:.,|~-]+$", "", line)  # specks behind the price
        line = OCR_SPLIT_DECIMALS_RE.sub(",", line)
        line = OCR_TO_PAY_RE.sub("ZU ZAHLEN ", line)
        line = re.sub(r"(?<=\d,\d{2})\s*€([12AB])$", r" € \1", line)  # flag glued to the euro sign
        line = OCR_SPECK_IN_DECIMALS_RE.sub("", line)
        line = OCR_TAX_TWO_RE.sub(" € 2", line)
        line = OCR_TAX_ONE_RE.sub(" € 1", line)
        line = OCR_TAX_FLAG_RE.sub(" A", line)
    line = LEADING_EURO_RE.sub(r"\1", line)
    return LEADING_EAN_RE.sub(lambda m: m.group("qty") or "", line)


# Opening hours: "7:00 - 21:00 Uhr"
TIME_RANGE_RE = re.compile(r"\d{1,2}:\d{2}\s*(?:-|–|bis)\s*\d{1,2}:\d{2}")
# Paid amount on the card slip, used only if no total line is readable
CARD_TOTAL_RE = re.compile(r"(?im)^\s*kartenzahlung\W+(?P<amount>\d{1,5},\d{2})\s*(?:€|EUR)?\s*$")


def _to_float(val: str) -> float:
    cleaned = val.strip().replace(" ", "")
    # Handle German thousands separator if both dot and comma exist (e.g. 1.234,56)
    if "." in cleaned and "," in cleaned:
        cleaned = cleaned.replace(".", "").replace(",", ".")
    else:
        cleaned = cleaned.replace(",", ".")
    return float(cleaned)


def _extract_text_pdfplumber(pdf_bytes: bytes) -> str:
    try:
        import pdfplumber

        pages_text: list[str] = []
        with pdfplumber.open(io.BytesIO(pdf_bytes)) as pdf:
            for page in pdf.pages:
                # Default word-grouped extraction keeps left/right columns on one line
                # without fixed-grid character interleaving (common on EDEKA eBons).
                txt = page.extract_text(x_tolerance=2, y_tolerance=3) or ""
                if not txt.strip():
                    txt = page.extract_text(layout=True) or ""
                if txt.strip():
                    pages_text.append(txt)
        return "\n".join(pages_text)
    except Exception as exc:
        logger.debug("pdfplumber extraction failed: %s", exc)
        return ""


def _extract_text_pypdf(pdf_bytes: bytes) -> str:
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(pdf_bytes))
        pages = [page.extract_text() or "" for page in reader.pages]
        return "\n".join(pages)
    except Exception as exc:
        logger.debug("pypdf extraction failed: %s", exc)
        return ""


# Long side of the rendered page in pixels. A fixed DPI value is unsuitable: phone scans often use one PDF
# point per pixel, which at 250 dpi results in huge images and a pdftoppm timeout.
OCR_RENDER_LONG_SIDE = 6000
# Receipt width (px) and preparation tried one after another until the item prices add up to the receipt total.
# True = remove print showing through from the back of the paper (costs faint strokes on clean receipts).
OCR_PASSES = ((1500, False), (1500, True), (1000, False), (1200, True), (1700, False), (1700, True))


def _crop_to_content(img):
    """Remove the white page margin around a receipt (e.g. a narrow receipt printed to A4)."""
    box = img.point(lambda v: 255 if v < 245 else 0).getbbox()
    return img.crop(box) if box else img


def _straighten_lines(img):
    """Level text lines of a curved or slightly tilted receipt.

    Compares the vertical ink profile of neighbouring column strips, section by section, and shifts the
    strips so that item name and price end up on the same line again.
    """
    from PIL import Image, ImageOps

    strips, step, max_shift, half_window = 6, 4, 8, 70
    width, height = img.size
    rows = height // step
    if rows < 4 * max_shift or width < 100:
        return img

    ink = ImageOps.invert(img).resize((strips, rows), Image.BOX).tobytes()
    profiles: list[list[float]] = []
    for k in range(strips):
        column = ink[k::strips]
        cumulative = [0]
        for value in column:
            cumulative.append(cumulative[-1] + value)
        profile = []
        for i, value in enumerate(column):
            lo, hi = max(0, i - 12), min(rows, i + 12)
            profile.append(value - (cumulative[hi] - cumulative[lo]) / (hi - lo))
        profiles.append(profile)

    def best_shift(left: list[float], right: list[float], top: int, bottom: int) -> int | None:
        """Vertical shift between two strips, or None if they have no matching text lines."""
        scores = {
            shift: sum(left[y] * right[y + shift] for y in range(max(top, -shift), min(bottom, rows - shift)))
            for shift in range(-max_shift, max_shift + 1)
        }
        best = max(scores, key=lambda shift: (scores[shift], -abs(shift)))
        energy = sum(v * v for v in left[top:bottom]) * sum(v * v for v in right[top:bottom])
        if abs(best) == max_shift or scores[best] <= 0.3 * energy**0.5:
            return None  # maximum at the edge of the search range: neighbouring text line, not a real match
        return best

    sections = max(2, height // 400)
    middle = strips // 2
    measured: list[list[int | None]] = [[None] * strips for _ in range(sections + 1)]
    for j in range(sections + 1):
        measured[j][middle] = 0
        center = j * rows // sections
        top, bottom = max(0, center - half_window), min(rows, center + half_window)
        for order in (range(middle + 1, strips), range(middle - 1, -1, -1)):
            total, previous = 0, middle
            for k in order:
                shift = best_shift(profiles[previous], profiles[k], top, bottom)
                if shift is not None:  # otherwise a blank gap: compare the next strip with the last one with text
                    total, previous = total + shift, k
                    measured[j][k] = total

    # Median over neighbouring sections suppresses outliers (logo, barcode, page edge). Strips without text in
    # a section take the value of the nearest section that has some.
    offsets = [[0.0] * strips for _ in range(sections + 1)]
    for k in range(strips):
        known = [j for j in range(sections + 1) if measured[j][k] is not None]
        for j in range(sections + 1):
            near = [i for i in known if abs(i - j) <= 1] or sorted(known, key=lambda i: abs(i - j))[:1]
            if near:
                offsets[j][k] = statistics.median(measured[i][k] for i in near) * step

    def offset(j: int, x: int) -> float:
        pos = x / width * strips - 0.5
        k = max(0, min(strips - 2, int(pos)))
        return offsets[j][k] + (offsets[j][k + 1] - offsets[j][k]) * (pos - k)

    mesh = []
    for j in range(sections):
        y0, y1 = j * height // sections, (j + 1) * height // sections
        for k in range(strips):
            x0, x1 = k * width // strips, (k + 1) * width // strips
            quad = (
                x0, y0 + offset(j, x0), x0, y1 + offset(j + 1, x0),
                x1, y1 + offset(j + 1, x1), x1, y0 + offset(j, x1),
            )  # fmt: skip
            mesh.append(((x0, y0, x1, y1), quad))
    return img.transform((width, height), Image.MESH, mesh, Image.BICUBIC, fillcolor=255)


def _raise_contrast(img):
    """Darken faded print and whiten the paper, depending on how much of the image is covered by print."""
    from PIL import ImageOps

    histogram = img.histogram()
    pixels, seen, paper = sum(histogram), 0, 255
    for level, count in enumerate(histogram):
        seen += count
        if seen * 2 >= pixels:
            paper = level  # median brightness
            break
    print_share = 100 * sum(histogram[: max(0, paper - 40)]) / pixels
    return ImageOps.autocontrast(img, cutoff=(min(2.0, print_share * 0.4), 2))


def _remove_show_through(img):
    """Keep only print clearly darker than its surroundings; drops show-through, shadows and creases."""
    from PIL import Image, ImageChops, ImageFilter

    small = img.resize((max(1, img.width // 8), max(1, img.height // 8)), Image.BOX)
    paper = small.filter(ImageFilter.MaxFilter(9)).filter(ImageFilter.GaussianBlur(4)).resize(img.size, Image.BILINEAR)
    ink = ImageChops.subtract(paper, img)
    histogram = ink.histogram()
    limit, seen, darkest = sum(histogram) / 100, 0, 255
    while darkest > 1 and seen + histogram[darkest] < limit:  # ink strength of the darkest 1 %
        seen += histogram[darkest]
        darkest -= 1
    low = darkest * 0.1
    return ink.point(lambda v: 255 - max(0, min(255, round((v - low) * 255 / (darkest - low)))))


def _ocr_image(img) -> str:
    import pytesseract

    # Try German first, fallback to English/default
    try:
        return pytesseract.image_to_string(img, lang="deu", config="--psm 6")
    except Exception:
        return pytesseract.image_to_string(img, config="--psm 6")


def _iter_ocr_texts(pdf_bytes: bytes) -> Iterator[str]:
    """Render the PDF once and yield one German Tesseract OCR reading per entry in OCR_PASSES."""
    if not shutil.which("pdftoppm") or not shutil.which("tesseract"):
        logger.warning("OCR skipped: pdftoppm or tesseract not installed on system.")
        return
    try:
        from PIL import Image

        with tempfile.TemporaryDirectory() as tmpdir:
            pdf_path = Path(tmpdir) / "receipt.pdf"
            pdf_path.write_bytes(pdf_bytes)
            # Uncompressed grayscale (PGM): PNG compression alone can take longer than the rendering
            subprocess.run(
                ["pdftoppm", "-gray", "-scale-to", str(OCR_RENDER_LONG_SIDE), str(pdf_path), str(Path(tmpdir) / "page")],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=45,
            )
            pages = sorted(Path(tmpdir).glob("page-*.pgm"))
            for target_width, show_through in OCR_PASSES:
                texts: list[str] = []
                for page_path in pages:
                    with Image.open(page_path) as page:
                        img = _crop_to_content(page.convert("L"))
                    # Wide pages (A4 letters, flatbed scans) hold smaller print: keep about 250 dpi
                    width = max(target_width, 2000) if img.width * 2 > img.height else target_width
                    img = img.resize((width, max(1, round(img.height * width / img.width))), Image.LANCZOS)
                    img = _straighten_lines(img)
                    img = _remove_show_through(img) if show_through else _raise_contrast(img)
                    txt = _ocr_image(img)
                    if txt.strip():
                        texts.append(txt)
                yield "\n".join(texts)
    except Exception as exc:
        logger.warning("OCR extraction failed: %s", exc)


def _extract_embedded_text(pdf_bytes: bytes) -> str:
    text = _extract_text_pdfplumber(pdf_bytes)
    if len(text.strip()) < 40:
        alt = _extract_text_pypdf(pdf_bytes)
        if len(alt.strip()) > len(text.strip()):
            text = alt
    return text


def normalize_merchant(name: str) -> str:
    """Map branch / legal-entity names to the chain name (e.g. "REWE Markt GmbH" -> "REWE")."""
    clean = re.sub(r"\s+", " ", name or "").strip()
    for pattern, canonical in MERCHANT_PATTERNS:
        if canonical not in GENERIC_MERCHANTS and re.search(pattern, clean, re.IGNORECASE):
            return canonical
    return clean


def detect_merchant(text: str, filename: str = "") -> str:
    """Detect supermarket / merchant name from receipt text or filename."""
    lines = text.splitlines()
    # 1. Header lines (exclude VAT/tax lines so 'Netto / Brutto' never triggers 'Netto')
    header_lines = [ln for ln in lines[:18] if not VAT_CONTEXT_RE.search(ln)]
    header_sample = "\n".join(header_lines)

    for pattern, canonical in MERCHANT_PATTERNS:
        if re.search(pattern, header_sample, re.IGNORECASE):
            return canonical
    for ln in header_lines[:6]:
        if HEADER_NETTO_RE.match(ln):
            return "Netto"

    # 2. Filename check (e.g. "Kaufland_2026-12-10.pdf" or "netto_bon.pdf")
    if filename:
        for pattern, canonical in MERCHANT_PATTERNS:
            if re.search(pattern, filename, re.IGNORECASE):
                return canonical
        if re.search(r"\bnetto\b", filename, re.IGNORECASE):
            return "Netto"

    # 3. Full receipt text (excluding VAT lines)
    body_non_vat = "\n".join(ln for ln in lines if not VAT_CONTEXT_RE.search(ln))
    for pattern, canonical in MERCHANT_PATTERNS:
        if re.search(pattern, body_non_vat, re.IGNORECASE):
            return canonical

    # 4. Exclusive private-label / loyalty card signals (when top store logo is an image)
    for pattern, canonical in PRIVATE_LABEL_MERCHANT_PATTERNS:
        if re.search(pattern, text, re.IGNORECASE):
            return canonical

    # 5. Fallback: first non-empty textual line that looks like a shop title
    for line in lines[:6]:
        clean = re.sub(r"\s+", " ", line).strip()
        if len(clean) >= 3 and not re.search(r"^\d+[\d\s.,:/-]+$", clean):
            if not re.search(r"(?i)(kassenbon|quittung|beleg|rechnung|ebon|datum)", clean):
                return clean[:48]
    return "Unbekannter Händler"


def detect_date_and_time(text: str, fallback_date: date | None = None) -> tuple[str, str]:
    """Detect receipt date (YYYY-MM-DD) and optional time (HH:MM)."""
    today = date.today()
    candidates: list[date] = []

    for match in DATE_DMY_RE.finditer(text):
        d, m, y = int(match.group("d")), int(match.group("m")), int(match.group("y"))
        if y < 100:
            y += 2000
        try:
            dt = date(y, m, d)
            if 2015 <= dt.year <= today.year + 1:
                candidates.append(dt)
        except ValueError:
            continue

    for match in DATE_YMD_RE.finditer(text):
        y, m, d = int(match.group("y")), int(match.group("m")), int(match.group("d"))
        try:
            dt = date(y, m, d)
            if 2015 <= dt.year <= today.year + 1:
                candidates.append(dt)
        except ValueError:
            continue

    chosen_date = candidates[0] if candidates else (fallback_date or today)
    time_text = TIME_RANGE_RE.sub(" ", text)
    dated_lines = [ln for ln in time_text.splitlines() if DATE_DMY_RE.search(ln) or DATE_YMD_RE.search(ln)]
    time_match = TIME_RE.search("\n".join(dated_lines)) or TIME_RE.search(time_text)
    chosen_time = f"{time_match.group('h')}:{time_match.group('m')}" if time_match else ""
    return chosen_date.isoformat(), chosen_time


def detect_total(text: str) -> float | None:
    """Extract the stated total amount from the receipt text."""
    # REWE lists discounts once more after the receipt, with a "Summe" of their own
    benefits = re.search(r"(?im)^.*\bvorteile\b.*\bheute\b", text)
    if benefits and TOTAL_LINE_RE.search(text[: benefits.start()]):
        text = text[: benefits.start()]
    matches = list(TOTAL_LINE_RE.finditer(text))
    if not matches:
        card = CARD_TOTAL_RE.search(text)
        return round(_to_float(card.group("amount")), 2) if card else None
    # Prefer the last explicit SUMME / GESAMT / ZU ZAHLEN line. Rows with three or more amounts are the
    # VAT table footer ("Gesamtbetrag 23,81 2,70 26,51" = net, tax, gross), whose first amount is the net
    # value. Use those only if nothing else states a total, and then take the gross (largest) amount.
    vat_table_total: float | None = None
    for match in reversed(matches):
        pos = match.start("amount")
        line_end = text.find("\n", pos)
        line = text[text.rfind("\n", 0, pos) + 1 : line_end if line_end != -1 else len(text)]
        if SAVINGS_RE.search(line):  # "Sie haben insgesamt €2,19 gespart!"
            continue
        amounts = [_to_float(a) for a in AMOUNT_RE.findall(line)]
        if len(amounts) >= 3:
            if vat_table_total is None and max(amounts) > 0:
                vat_table_total = round(max(amounts), 2)
            continue
        val = _to_float(match.group("amount"))
        if val > 0:
            return round(val, 2)
    return vat_table_total


def _printed_total_matching(text: str, items_sum: float, detected_total: float) -> bool:
    """True if the sum of the items is printed as paid amount at least as often as the total.

    Scans state the amount several times (total line, card slip, VAT table), and matching items decide a tie.
    """
    amounts: Counter[float] = Counter()
    for line in text.splitlines():
        if SAVINGS_RE.search(line):
            continue
        if re.search(r"(?i)summe|gesamt|zahl(?:en|ung)|betrag|brutto|total|visa|girocard|^\W*(?:eur|€)|^\W*[12AB]\b.*%?", line):
            amounts.update({_to_float(a) for a in AMOUNT_RE.findall(line)})
    return amounts[items_sum] >= 2 and amounts[items_sum] >= amounts[detected_total]


def _repair_euro_read_as_digit(items: list[ParsedItem], total: float) -> bool:
    """Fix one price whose "€" was read as "6" ("€4,95" -> "64,95").

    Changes a price only if the items then add up exactly to the receipt total, for exactly one item.
    """
    excess = round(sum(it.total_price for it in items) - total, 2)
    matches = [
        it
        for it in items
        if it.quantity == 1.0 and f"{it.total_price:.2f}".startswith("6") and it.total_price > excess > 0
        and excess == 6 * 10 ** (len(f"{it.total_price:.2f}") - 4)
    ]  # fmt: skip
    if len(matches) != 1:
        return False
    matches[0].total_price = matches[0].unit_price = round(matches[0].total_price - excess, 2)
    return True


def parse_receipt_text(
    text: str,
    filename: str = "",
    custom_rules: Iterable[CustomRule] = (),
    currency: str = "EUR",
    fallback_date: date | None = None,
    used_ocr: bool = False,
) -> ParsedReceipt:
    """Parse extracted text from a German supermarket receipt into structured items."""
    custom_rules_list = list(custom_rules)
    merchant = detect_merchant(text, filename=filename)
    receipt_date, receipt_time = detect_date_and_time(text, fallback_date=fallback_date)

    raw_lines = [
        re.sub(r"\s{2,}", "  ", _normalize_line(ln.strip(), used_ocr)) for ln in text.splitlines() if ln.strip()
    ]
    detected_total = detect_total("\n".join(raw_lines))

    items: list[ParsedItem] = []
    pending_qty: tuple[float, str, float] | None = None
    reached_summary = False
    in_coupon_section = False

    for line in raw_lines:
        # Stop item scanning once we hit the receipt total block
        if SECTION_END_PATTERNS.match(line):
            # Only stop if we already collected at least one item or if it's clearly the summary
            if items:
                reached_summary = True
                break
            continue

        if reached_summary:
            break

        # Check for standalone quantity/weight detail line (e.g. "2 Stk x 1,49" or "0,540 kg x 2,99 EUR/kg")
        qty_match = QTY_DETAIL_RE.match(line)
        if qty_match:
            try:
                qty = _to_float(qty_match.group("qty"))
                unit_raw = (qty_match.group("unit") or qty_match.group("per_unit") or "Stk").rstrip(".")
                unit = "Stk" if unit_raw.lower() in {"x", "*", "st", "stk", ""} else unit_raw.lower()
                unit_price = _to_float(qty_match.group("unit_price"))
                line_total_str = qty_match.group("line_total")

                # If previous line was an item whose total matches qty*unit_price (e.g. LIDL/REWE format:
                #   "MILBONA MILCH"
                #   "2 x 1,09      2,18 B"  OR  "MILBONA MILCH   2,18 B" followed by "2 Stk x 1,09")
                # Returned deposits are negative, but their quantity line is not ("-1,80", "12 Stk x 0,15")
                if items and abs(abs(items[-1].total_price) - round(qty * unit_price, 2)) <= 0.03:
                    items[-1].quantity = qty
                    items[-1].unit = unit
                    items[-1].unit_price = round(unit_price if items[-1].total_price >= 0 else -unit_price, 2)
                elif line_total_str is not None and items and items[-1].total_price == 0.0:
                    lt = _to_float(line_total_str.rstrip("-"))
                    if line_total_str.endswith("-"):
                        lt = -abs(lt)
                    items[-1].quantity = qty
                    items[-1].unit = unit
                    items[-1].unit_price = round(unit_price, 2)
                    items[-1].total_price = round(lt, 2)
                else:
                    pending_qty = (qty, unit, round(unit_price, 2))
                continue
            except ValueError:
                pass

        if COUPON_SECTION_RE.search(line):
            in_coupon_section = True
            pending_qty = None
            continue

        if _is_subtotal_line(line):
            in_coupon_section = False
            pending_qty = None
            continue

        if NON_ITEM_PATTERNS.match(line):
            pending_qty = None
            continue

        # Match standard item line ending with price
        price_match = PRICE_LINE_RE.match(line)
        if not price_match:
            # Some receipts (like REWE/LIDL multi-line items) put item name on line 1,
            # and "2 Stk x 1,49     2,98 B" on line 2. Detect name-only candidate if next line has qty+total.
            continue

        raw_name = re.sub(r"\s+", " ", price_match.group("name")).strip(" .:-")
        if not raw_name or len(raw_name) < 2:
            continue
        if NON_ITEM_PATTERNS.match(raw_name):
            continue
        # Skip pure numeric/date/phone strings accidentally matched
        if re.fullmatch(r"[\d\s.,:/-]+", raw_name):
            continue

        try:
            price_val = _to_float(price_match.group("amount"))
        except ValueError:
            continue

        is_negative = bool(price_match.group("sign") or price_match.group("trail_minus")) or in_coupon_section
        if is_negative:
            price_val = -abs(price_val)
        price_val = round(price_val, 2)

        # Sanity bound against absurd numbers (like customer IDs parsed as prices)
        if abs(price_val) > 5000:
            continue

        tax_class = (price_match.group("tax") or "").strip()

        qty = 1.0
        unit = "Stk"
        unit_price = price_val
        quantity_hint = None

        # Apply pending quantity line (when qty line preceded the item)
        if pending_qty is not None:
            p_qty, p_unit, p_up = pending_qty
            if abs(round(p_qty * p_up, 2) - abs(price_val)) <= 0.05:
                qty, unit, unit_price = p_qty, p_unit, p_up
            elif used_ocr:
                quantity_hint = pending_qty
            pending_qty = None
        else:
            # Check "2X NAME 3,35" (Rossmann), then inline quantity prefix like "2x BREZEL"
            qu = QTY_AND_UNIT_PRICE_RE.match(raw_name)
            up = _to_float(qu.group("unit_price")) if qu else 0.0
            count = round(price_val / up) if up > 0 else 0
            iq = INLINE_QTY_RE.match(raw_name)
            if qu and 1 <= count <= 99 and abs(count * up - price_val) <= 0.01:
                qty, unit_price, raw_name = float(count), round(up, 2), qu.group("rest").strip(" .:-")
            elif iq:
                qty_int = int(iq.group("qty"))
                if 1 <= qty_int <= 99:
                    qty = float(qty_int)
                    raw_name = iq.group("rest").strip()
                    unit_price = round(price_val / qty, 2)
            else:
                # Check EDEKA App inline suffix like "Bio E.Haferflocken 0,85 € x 2"
                su = INLINE_UNIT_QTY_SUFFIX_RE.match(raw_name)
                if su:
                    try:
                        s_qty = _to_float(su.group("qty"))
                        s_up = _to_float(su.group("unit_price"))
                        if s_qty > 0 and abs(round(s_qty * s_up, 2) - abs(price_val)) <= 0.05:
                            qty = s_qty
                            unit_price = round(s_up, 2)
                            raw_name = su.group("rest").strip(" .:-")
                    except ValueError:
                        pass

        is_deposit = bool(DEPOSIT_RE.search(raw_name))
        if is_deposit:  # "PFANDWERT 0,25", "PFAND 0,15 EUR": deposit per piece printed behind the name
            raw_name = re.sub(r"\s+\d{1,2}[.,]\d{2}(?:\s*(?:€|EURO?))?$", "", raw_name)
        is_discount = bool(DISCOUNT_RE.search(raw_name)) or (price_val < 0 and not is_deposit)

        category, product_group = categorize_item(
            raw_name,
            custom_rules=custom_rules_list,
            is_deposit=is_deposit,
            is_discount=is_discount,
        )

        items.append(
            ParsedItem(
                raw_name=raw_name,
                product_group=product_group,
                category=category,
                quantity=qty,
                unit=unit,
                unit_price=unit_price,
                total_price=price_val,
                tax_class=tax_class,
                is_deposit=is_deposit,
                is_discount=is_discount,
                quantity_hint=quantity_hint,
            )
        )

    # Second pass: catch REWE/LIDL style 2-line items where line 1 is product name (no price)
    # and line 2 is "2 Stk x 1,49     2,98 B"
    if len(raw_lines) >= 2:
        items_by_sig = {(it.raw_name, it.total_price) for it in items}
        extra_items: list[ParsedItem] = []
        for idx in range(1, len(raw_lines)):
            curr = raw_lines[idx]
            prev = raw_lines[idx - 1]
            if SECTION_END_PATTERNS.match(curr):
                break
            qm = QTY_DETAIL_RE.match(curr)
            if not qm or not qm.group("line_total"):
                continue
            if PRICE_LINE_RE.match(prev) or NON_ITEM_PATTERNS.match(prev) or QTY_DETAIL_RE.match(prev):
                continue
            name_clean = re.sub(r"\s+", " ", prev).strip(" .:-")
            if len(name_clean) < 2 or re.fullmatch(r"[\d\s.,:/-]+", name_clean):
                continue
            lt_raw = qm.group("line_total")
            lt = _to_float(lt_raw.rstrip("-"))
            if lt_raw.endswith("-"):
                lt = -abs(lt)
            lt = round(lt, 2)
            if (name_clean, lt) in items_by_sig:
                continue
            qty = _to_float(qm.group("qty"))
            unit_raw = (qm.group("unit") or qm.group("per_unit") or "Stk").rstrip(".")
            unit = "Stk" if unit_raw.lower() in {"x", "*", "st", "stk", ""} else unit_raw.lower()
            up = round(_to_float(qm.group("unit_price")), 2)
            is_deposit = bool(DEPOSIT_RE.search(name_clean))
            is_discount = bool(DISCOUNT_RE.search(name_clean)) or (lt < 0 and not is_deposit)
            cat, grp = categorize_item(
                name_clean,
                custom_rules=custom_rules_list,
                is_deposit=is_deposit,
                is_discount=is_discount,
            )
            extra_items.append(
                ParsedItem(
                    raw_name=name_clean,
                    product_group=grp,
                    category=cat,
                    quantity=qty,
                    unit=unit,
                    unit_price=up,
                    total_price=lt,
                    is_deposit=is_deposit,
                    is_discount=is_discount,
                )
            )
        if extra_items:
            items.extend(extra_items)

    items_sum = round(sum(it.total_price for it in items), 2)
    if used_ocr and detected_total is not None and _repair_euro_read_as_digit(items, detected_total):
        items_sum = round(sum(it.total_price for it in items), 2)
    # Coupons printed as positive amounts: subtract them if exactly that yields the receipt total
    coupons = [it for it in items if it.total_price > 0 and COUPON_NAME_RE.search(it.raw_name)]
    if coupons and detected_total is not None and abs(items_sum - detected_total) > 0.05:
        flipped_sum = round(items_sum - 2 * sum(it.total_price for it in coupons), 2)
        if abs(flipped_sum - detected_total) <= 0.01:
            for it in coupons:
                it.total_price, it.unit_price, it.is_discount = -it.total_price, -it.unit_price, True
            items_sum = flipped_sum
    if used_ocr and items and detected_total not in (None, items_sum):
        if _printed_total_matching("\n".join(raw_lines), items_sum, detected_total):
            detected_total = items_sum
    warnings: list[str] = []

    if detected_total is not None:
        total_amount = detected_total
    else:
        total_amount = max(items_sum, 0.0)
        if items:
            warnings.append("Gesamtsumme nicht explizit gefunden – aus Einzelpositionen berechnet.")

    # Compute confidence score (0.0 .. 1.0)
    if not items:
        confidence = 0.15 if detected_total else 0.05
        warnings.append("Keine Einzelartikel erkannt.")
    elif detected_total is not None and detected_total > 0:
        diff = abs(items_sum - detected_total)
        ratio = diff / detected_total
        if diff <= 0.005:
            confidence = 0.98
        elif ratio <= 0.05:
            confidence = 0.88
            warnings.append(
                f"Kleine Rundungs-/Positionsabweichung: Positionen {items_sum:.2f} {currency} vs. Bon {detected_total:.2f} {currency}."
            )
        elif ratio <= 0.20:
            confidence = 0.65
            warnings.append(
                f"Positions-Summe ({items_sum:.2f} {currency}) weicht von Bon-Summe ({detected_total:.2f} {currency}) ab."
            )
        else:
            confidence = 0.40
            warnings.append(
                f"Größere Abweichung: Positionen {items_sum:.2f} {currency} vs. Bon {detected_total:.2f} {currency}."
            )
    else:
        confidence = 0.72

    if used_ocr:
        confidence = round(max(0.1, confidence - 0.08), 2)

    return ParsedReceipt(
        merchant=merchant,
        receipt_date=receipt_date,
        receipt_time=receipt_time,
        total_amount=round(total_amount, 2),
        currency=currency,
        items=items,
        raw_text=text,
        parser_used="local+ocr" if used_ocr else "local",
        confidence=round(confidence, 2),
        warnings=warnings,
        total_detected=detected_total is not None,
    )


def _one_digit_variants(price: float) -> set[float]:
    """All prices that differ from the given one in exactly one digit."""
    digits = f"{abs(price):.2f}"
    sign = -1 if price < 0 else 1
    return {
        sign * float(digits[:i] + d + digits[i + 1 :])
        for i, old in enumerate(digits)
        if old != "."
        for d in "0123456789"
        if d != old
    }


def _combine_readings(readings: list[ParsedReceipt], correct_digit: bool = False) -> ParsedReceipt | None:
    """Merge several OCR readings of the same receipt, each of which has some wrong or missing prices.

    Items are matched by name and order. For every item one of the prices actually read is chosen, so that the
    prices add up exactly to the most frequently read total; among those the most frequently read prices win.
    Returns None if no combination matches or if several are equally likely.
    """
    totals = Counter(r.total_amount for r in readings if r.total_detected)
    if len(readings) < 3 or not totals:
        return None
    total, votes = totals.most_common(1)[0]
    if votes < 2:
        return None

    slots: list[list[ParsedItem]] = []
    for reading in sorted(readings, key=lambda r: len(r.items), reverse=True):
        position = 0
        for item in reading.items:
            scores = [
                max(difflib.SequenceMatcher(None, item.raw_name.lower(), o.raw_name.lower()).ratio() for o in slot)
                for slot in slots[position:]
            ]
            if scores and max(scores) >= 0.7:
                position += scores.index(max(scores))
                slots[position].append(item)
            else:
                slots.insert(position, [item])
            position += 1

    # Best-voted price selection per reachable sum (in cents). State: (sum, digit corrected) -> (votes, prices,
    # ambiguous). With correct_digit, one price may differ in a single digit from what was read, e.g. a blurred "6"
    # that is always read as "5"; the receipt total then acts as a check sum.
    State = dict[tuple[int, bool], tuple[int, tuple[float | None, ...], bool]]
    states: State = {(0, False): (0, (), False)}
    favourites: list[set[float | None]] = []
    for slot in slots:
        weights: Counter[float | None] = Counter()
        for it in slot:
            # A price confirmed by quantity x unit price is more reliable than a single misreadable number
            weights[it.total_price] += 3 if it.quantity != 1.0 else 1
            if it.quantity_hint:
                weights[round(it.quantity_hint[0] * it.quantity_hint[2], 2)] += 2
        if len(slot) < 2:
            weights[None] += 1  # seen only once: may be noise instead of an item
        favourites.append({price for price, votes in weights.items() if votes == max(weights.values())})
        options = [(price, votes, False) for price, votes in weights.items()]
        if correct_digit:
            # Conflicting readings that are all one digit off the same price ("2,55", "2,05" -> 2,65) support it
            variants = Counter(v for price in weights if price for v in _one_digit_variants(price))
            options += [(v, count - 1, True) for v, count in variants.items() if v not in weights]
        following: State = {}
        for (cents, corrected), (score, chosen, ambiguous) in states.items():
            for price, votes, correction in options:
                if corrected and correction:
                    continue
                key = (cents + round((price or 0) * 100), corrected or correction)
                known = following.get(key)
                if known is None or score + votes > known[0]:
                    following[key] = (score + votes, (*chosen, price), ambiguous)
                elif score + votes == known[0]:
                    following[key] = (known[0], known[1], True)
        if len(following) > 50000:
            return None
        states = following
    matches = [m for m in (states.get((round(total * 100), c)) for c in (False, True)) if m]
    if not matches:
        return None
    best_votes = max(m[0] for m in matches)
    winners = [m for m in matches if m[0] == best_votes]
    if len(winners) > 1 or winners[0][2]:
        return None  # several equally likely solutions: do not guess
    match = winners[0]
    # Overruling the most frequent price of several items is likely a coincidence: wait for more readings
    if not correct_digit and sum(price not in fav for price, fav in zip(match[1], favourites)) > 1:
        return None

    items: list[ParsedItem] = []
    for slot, price in zip(slots, match[1]):
        if price is None:
            continue
        same_price = [it for it in slot if it.total_price == price]
        corrected_price = replace(slot[0], quantity=1.0, unit="Stk", unit_price=price, total_price=price)
        name = Counter(it.raw_name for it in slot).most_common(1)[0][0]
        source = next((it for it in slot if it.raw_name == name), slot[0])
        quantity = max(same_price, key=lambda it: it.quantity != 1.0, default=corrected_price)
        if quantity.quantity == 1.0:
            for it in slot:
                if it.quantity_hint and round(it.quantity_hint[0] * it.quantity_hint[2], 2) == price:
                    qty, unit, unit_price = it.quantity_hint
                    quantity = replace(it, quantity=qty, unit=unit, unit_price=unit_price, total_price=price)
                    break
        items.append(
            replace(
                quantity,
                raw_name=name,
                product_group=source.product_group,
                category=source.category,
            )
        )
    base = max(readings, key=lambda r: (r.total_amount == total, r.confidence))
    times = Counter(r.receipt_time for r in readings if r.receipt_time)
    return replace(
        base,
        receipt_date=Counter(r.receipt_date for r in readings).most_common(1)[0][0],
        receipt_time=times.most_common(1)[0][0] if times else "",
        total_amount=total,
        items=items,
        confidence=0.8,
        warnings=["Scan schwer lesbar: Preise aus mehreren Lesungen kombiniert, bitte prüfen."],
    )


def parse_pdf_receipt(
    pdf_bytes: bytes,
    filename: str = "",
    custom_rules: Iterable[CustomRule] = (),
    ocr_enabled: bool = True,
    currency: str = "EUR",
    fallback_date: date | None = None,
) -> ParsedReceipt:
    """Extract text (with optional OCR) from a PDF receipt and parse it."""

    def parse(text: str, used_ocr: bool) -> ParsedReceipt:
        return parse_receipt_text(
            text=text,
            filename=filename,
            custom_rules=rules,
            currency=currency,
            fallback_date=fallback_date,
            used_ocr=used_ocr,
        )

    rules = list(custom_rules)
    text = _extract_embedded_text(pdf_bytes)
    best = parse(text, used_ocr=False)
    if len(text.strip()) >= 40 or not ocr_enabled:
        return best

    # Scans: read the image in several ways and stop as soon as the item prices add up to the receipt total,
    # either within one reading or by combining the readings so far. Otherwise keep the most consistent one.
    readings: list[ParsedReceipt] = []
    for ocr_text in _iter_ocr_texts(pdf_bytes):
        if len(ocr_text.strip()) <= len(text.strip()):
            continue
        reading = parse(ocr_text, used_ocr=True)
        if reading.items and not reading.warnings:
            return reading
        readings.append(reading)
        combined = _combine_readings(readings)
        if combined:
            return combined
    combined = _combine_readings(readings, correct_digit=True)
    if combined:
        return combined
    # Without a printed total there is nothing to check the prices against
    return max(readings, key=lambda r: (r.total_detected, r.confidence), default=best)
