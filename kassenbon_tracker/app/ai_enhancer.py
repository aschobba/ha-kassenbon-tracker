"""Optional hybrid AI receipt extraction and categorization (Gemini, OpenAI, Ollama)."""

from __future__ import annotations

import difflib
import json
import logging
import re
from dataclasses import replace
from typing import Iterable

import httpx

from app.categorizer import DEFAULT_CATEGORIES, PRODUCT_GROUPS, CustomRule, categorize_item, match_custom_rule, match_strong_rule
from app.config import DEFAULT_AI_BASE_URL, DEFAULT_AI_MODEL, AppConfig
from app.parser import ParsedItem, ParsedReceipt, detect_total, normalize_merchant

logger = logging.getLogger(__name__)

ALLOWED_CATEGORIES = [c.name for c in DEFAULT_CATEGORIES]

SYSTEM_PROMPT = f"""Du bist ein präziser Parser für deutsche Kassenbons.
Extrahiere alle Einkaufsdaten aus dem Kassenbon-Text als reines JSON-Objekt (ohne Markdown-Codeblöcke).

Erlaubte Kategorien (wähle exakt einen dieser Namen):
{json.dumps(ALLOWED_CATEGORIES, ensure_ascii=False)}

JSON-Format:
{{
  "merchant": "Supermarktname (z. B. REWE, EDEKA, LIDL, ALDI Süd, dm, Rossmann, Kaufland)",
  "receipt_date": "YYYY-MM-DD",
  "receipt_time": "HH:MM oder leer",
  "total_amount": 12.34,
  "items": [
    {{
      "raw_name": "Original-Artikelname vom Bon",
      "product_group": "Kurze normalisierte Produktgruppe (z. B. Milch, Bananen, Käse, Brot, Kaffee)",
      "category": "Eine der erlaubten Kategorien",
      "quantity": 1.0,
      "unit": "Stk oder kg oder l",
      "unit_price": 1.99,
      "total_price": 1.99,
      "is_deposit": false,
      "is_discount": false
    }}
  ]
}}

Regeln:
- Ignoriere Zahlungszeilen (EC-Karte, Bar, Rückgeld), MwSt-Tabellen, TSE-Daten und Fußzeilen.
- Pfand/Leergut als is_deposit=true und Kategorie "Pfand & Leergut" (Leergutrückgabe mit negativem total_price).
- Rabatte/Coupons als is_discount=true mit negativem total_price und Kategorie "Rabatte & Coupons".
- total_price ist immer der auf der Artikelzeile gedruckte Betrag. Eine Folgezeile wie "2 Stk x 1,69" oder "Handeingabe E-Bon 0,995 kg" gehört zum Artikel darüber: Sie ist kein eigener Artikel, und total_price wird nicht noch einmal multipliziert.
- Artikelnamen sind oft abgekürzt. Berücksichtige Händler und Marke: In Drogerien (Rossmann, dm, Müller) sind es meist Drogerie- oder Haushaltsartikel. Beispiele: KÜTU/KÜTÜ = Küchentücher, TOPA = Toilettenpapier, ZB = Zahnbürste, ZC = Zahncreme.
- Verwende für "product_group" nach Möglichkeit eine dieser Gruppen, nur sonst eine eigene kurze: {json.dumps([g for g, _ in PRODUCT_GROUPS], ensure_ascii=False)}
- "category" muss wörtlich aus der Liste stammen. "Sonstiges" nur, wenn wirklich keine andere Kategorie passt.
- Eine einzelne "1", "2", "A" oder "B" ganz rechts hinter dem Preis ist der Steuersatz, niemals die Menge.
- Bei ALDI steht die Mengen- oder Gewichtszeile ("5 x 1,69 €", "0,509 kg x 5,98 €/kg") ÜBER dem Artikel, zu dem sie gehört. Der Preis pro kg ist nie der total_price.
- Alle Beträge als Dezimalzahl mit Punkt (z. B. 1.99, nicht "1,99").
"""


def should_invoke_ai(config: AppConfig, local_result: ParsedReceipt) -> bool:
    """Decide whether hybrid AI should refine or replace the local parser result."""
    if config.ai_provider == "none":
        return False
    if config.ai_provider in {"gemini", "openai"} and not config.ai_api_key:
        return False
    if not local_result.raw_text.strip():
        return False

    if config.ai_mode == "always":
        return True

    # Fallback mode: invoke AI if confidence is low, no items were found, or many items fell into "Sonstiges"
    if not local_result.items or local_result.confidence < 0.78:
        return True
    unknown_count = sum(1 for item in local_result.items if item.category == "Sonstiges")
    if len(local_result.items) >= 3 and (unknown_count / len(local_result.items)) > 0.35:
        return True
    return False


def _extract_json_block(text: str) -> dict:
    cleaned = text.strip()
    # Strip ```json ... ``` fences if present
    fence = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, re.DOTALL)
    if fence:
        cleaned = fence.group(1)
    else:
        brace = re.search(r"\{.*\}", cleaned, re.DOTALL)
        if brace:
            cleaned = brace.group(0)
    return json.loads(cleaned)


def _call_gemini(config: AppConfig, receipt_text: str) -> dict:
    model = config.ai_model or "gemini-2.5-flash"
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    payload = {
        "contents": [
            {
                "role": "user",
                "parts": [
                    {"text": f"{SYSTEM_PROMPT}\n\nKassenbon-Text:\n{receipt_text[:14000]}"}
                ],
            }
        ],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
        },
    }
    with httpx.Client(timeout=45.0) as client:
        resp = client.post(url, params={"key": config.ai_api_key}, json=payload)
        resp.raise_for_status()
        data = resp.json()
    text = data["candidates"][0]["content"]["parts"][0]["text"]
    return _extract_json_block(text)


def _openai_endpoint(config: AppConfig) -> tuple[str, str]:
    """Return (base_url, model), ignoring the pre-filled Ollama URL and Gemini model."""
    base_url = (config.ai_base_url or "").strip().rstrip("/")
    if not base_url or base_url == DEFAULT_AI_BASE_URL:
        base_url = "https://api.openai.com/v1"
    if not base_url.endswith("/v1") and "openai.com" in base_url:
        base_url = f"{base_url}/v1"
    model = (config.ai_model or "").strip()
    # Other OpenAI-compatible endpoints may really serve a Gemini model, so keep it there
    if not model or (model == DEFAULT_AI_MODEL and "openai.com" in base_url):
        model = "gpt-4o-mini"
    return base_url, model


def _call_openai(config: AppConfig, receipt_text: str) -> dict:
    base_url, model = _openai_endpoint(config)
    url = f"{base_url}/chat/completions"
    payload = {
        "model": model,
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"Kassenbon-Text:\n{receipt_text[:14000]}"},
        ],
    }
    headers = {"Authorization": f"Bearer {config.ai_api_key}"}
    with httpx.Client(timeout=45.0) as client:
        resp = client.post(url, headers=headers, json=payload)
        resp.raise_for_status()
        data = resp.json()
    text = data["choices"][0]["message"]["content"]
    return _extract_json_block(text)


def _call_ollama(config: AppConfig, receipt_text: str) -> dict:
    base_url = (config.ai_base_url or "http://localhost:11434").rstrip("/")
    url = f"{base_url}/api/chat"
    model = config.ai_model if config.ai_model and config.ai_model != DEFAULT_AI_MODEL else "llama3.2"
    payload = {
        "model": model,
        "stream": False,
        "format": "json",
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": f"Kassenbon-Text:\n{receipt_text[:14000]}"},
        ],
    }
    with httpx.Client(timeout=90.0) as client:
        resp = client.post(url, json=payload)
        resp.raise_for_status()
        data = resp.json()
    text = data["message"]["content"]
    return _extract_json_block(text)


def _name_key(name: str) -> str:
    """Comparison key for item names; the AI may drop punctuation or a leading pack size."""
    return re.sub(r"^\d+\s+|[^\w]+", "", name.lower())


def _has_custom_rule_match(raw_name: str, custom_rules: list[CustomRule]) -> bool:
    return match_custom_rule(raw_name, custom_rules) is not None


def _allowed_category(name: str) -> str:
    """Map the AI's category to an allowed one; it sometimes shortens names ("Drogerie")."""
    if name in ALLOWED_CATEGORIES:
        return name
    words = set(re.findall(r"\w{4,}", name.lower()))
    matches = [c for c in ALLOWED_CATEGORIES if words & set(re.findall(r"\w{4,}", c.lower()))]
    return matches[0] if len(matches) == 1 else "Sonstiges"


def _find_ai_item(raw_name: str, by_name: dict[str, ParsedItem]) -> ParsedItem | None:
    """Same item in the AI answer; tolerates OCR errors the AI has corrected ("ALOVETTE" -> "ALOUETTE")."""
    key = _name_key(raw_name)
    if key in by_name:
        return by_name[key]
    close = difflib.get_close_matches(key, by_name, n=1, cutoff=0.85)
    return by_name[close[0]] if close else None


def _merge_ai_categories(
    local_items: list[ParsedItem],
    ai_items: list[ParsedItem],
    custom_rules: list[CustomRule] = [],
) -> list[ParsedItem]:
    """Keep the printed names, quantities and prices, and take category and product group from the AI."""
    by_name = {_name_key(it.raw_name): it for it in ai_items}
    merged: list[ParsedItem] = []
    for item in local_items:
        match = _find_ai_item(item.raw_name, by_name)
        if (
            match
            and not item.is_deposit
            and not item.is_discount
            and not _has_custom_rule_match(item.raw_name, custom_rules)
            and not match_strong_rule(item.raw_name)
            # "Sonstiges" from the AI must not replace a category the local rules did recognize
            and not (match.category == "Sonstiges" and item.category != "Sonstiges")
        ):
            item = replace(item, category=match.category, product_group=match.product_group)
        merged.append(item)
    return merged


def _keep_local_quantities(local_items: list[ParsedItem], ai_items: list[ParsedItem]) -> list[ParsedItem]:
    """AI items whose total is confirmed by the parser take its quantity; the AI confuses it with the VAT code."""
    by_name = {_name_key(it.raw_name): it for it in local_items}
    result = []
    for item in ai_items:
        local = _find_ai_item(item.raw_name, by_name)
        if local and local.total_price == item.total_price:
            item = replace(item, quantity=local.quantity, unit=local.unit, unit_price=local.unit_price)
        result.append(item)
    return result


def _add_missing_items(
    local_items: list[ParsedItem], ai_items: list[ParsedItem], stated_total: float
) -> list[ParsedItem]:
    """Add items only the AI recognized, as far as they bring the sum closer to the receipt total."""
    result = list(local_items)
    known = {_name_key(it.raw_name) for it in local_items}
    position = 0
    for item in ai_items:
        key = _name_key(item.raw_name)
        if difflib.get_close_matches(key, known, n=1, cutoff=0.8):
            position = next(
                (i + 1 for i, it in enumerate(result) if _name_key(it.raw_name) == key), min(position + 1, len(result))
            )
            continue
        missing = stated_total - sum(it.total_price for it in result)
        if abs(missing - item.total_price) < abs(missing) - 0.005:
            result.insert(position, item)
            position += 1
    return result


def enhance_with_ai(
    config: AppConfig,
    local_result: ParsedReceipt,
    custom_rules: Iterable[CustomRule] = (),
) -> ParsedReceipt:
    """Optionally enhance a locally parsed receipt using the configured AI provider."""
    if not should_invoke_ai(config, local_result):
        return local_result

    try:
        if config.ai_provider == "gemini":
            data = _call_gemini(config, local_result.raw_text)
        elif config.ai_provider == "openai":
            data = _call_openai(config, local_result.raw_text)
        elif config.ai_provider == "ollama":
            data = _call_ollama(config, local_result.raw_text)
        else:
            return local_result
    except Exception as exc:
        logger.warning("AI enhancement (%s) failed, keeping local parse: %s", config.ai_provider, exc)
        local_result.warnings.append(f"KI-Fallback fehlgeschlagen ({config.ai_provider}): {exc}")
        return local_result

    custom_rules_list = list(custom_rules)
    ai_items: list[ParsedItem] = []
    for raw_item in data.get("items", []):
        raw_name = str(raw_item.get("raw_name") or "").strip()
        if not raw_name:
            continue
        is_deposit = bool(raw_item.get("is_deposit", False))
        is_discount = bool(raw_item.get("is_discount", False))
        ai_cat = _allowed_category(str(raw_item.get("category") or "Sonstiges").strip())
        ai_group = str(raw_item.get("product_group") or raw_name).strip()

        strong = None if (is_deposit or is_discount) else match_strong_rule(raw_name)
        if strong:
            ai_cat, ai_group = strong
        elif ai_cat == "Sonstiges" and not (is_deposit or is_discount):
            # The AI often names a fitting product group ("Zahnpflege") but no category for it
            ai_cat = categorize_item(ai_group)[0]

        # Respect user's explicit custom rules even when AI is enabled
        if custom_rules_list and _has_custom_rule_match(raw_name, custom_rules_list):
            ai_cat, ai_group = categorize_item(
                raw_name,
                custom_rules=custom_rules_list,
                is_deposit=is_deposit,
                is_discount=is_discount,
            )

        try:
            qty = float(raw_item.get("quantity") or 1.0)
            total_price = round(float(raw_item.get("total_price") or 0.0), 2)
            unit_price = round(float(raw_item.get("unit_price") or (total_price / qty if qty else total_price)), 2)
        except (TypeError, ValueError):
            continue

        ai_items.append(
            ParsedItem(
                raw_name=raw_name,
                product_group=ai_group,
                category=ai_cat,
                quantity=qty,
                unit=str(raw_item.get("unit") or "Stk"),
                unit_price=unit_price,
                total_price=total_price,
                is_deposit=is_deposit,
                is_discount=is_discount,
            )
        )

    if not ai_items:
        return local_result

    merchant = normalize_merchant(str(data.get("merchant") or "")) or local_result.merchant
    receipt_date = str(data.get("receipt_date") or local_result.receipt_date).strip()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", receipt_date):
        receipt_date = local_result.receipt_date
    receipt_time = str(data.get("receipt_time") or local_result.receipt_time).strip()
    if receipt_time and not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", receipt_time):
        receipt_time = local_result.receipt_time

    try:
        total_amount = round(float(data.get("total_amount") or local_result.total_amount), 2)
    except (TypeError, ValueError):
        total_amount = local_result.total_amount

    # Language models miscalculate line totals (e.g. "3 Stk x 3,69" next to 11,07). If the locally read
    # prices add up to the stated total, they are right, so only the AI's categories are used.
    # Scans: the parser already cleaned up and combined several readings, the raw text is only one of them.
    stated_total = local_result.total_amount if local_result.total_detected else detect_total(local_result.raw_text)
    warnings: list[str] = []
    if local_result.items and stated_total is not None:
        total_amount = stated_total
        local_sum = round(sum(i.total_price for i in local_result.items), 2)
        ai_sum = round(sum(i.total_price for i in ai_items), 2)
        if abs(local_sum - stated_total) <= 0.005:
            ai_items = _merge_ai_categories(local_result.items, ai_items, custom_rules_list)
            warnings = list(local_result.warnings)
        elif abs(ai_sum - stated_total) <= 0.005:
            ai_items = _keep_local_quantities(local_result.items, ai_items)
        else:
            # Neither adds up. What the parser read is printed on the receipt, whereas the AI may invent
            # numbers, so only items the parser missed are taken from the AI.
            local_items = _merge_ai_categories(local_result.items, ai_items, custom_rules_list)
            ai_items = _add_missing_items(local_items, ai_items, stated_total)

    items_sum = round(sum(i.total_price for i in ai_items), 2)
    if total_amount <= 0:
        total_amount = max(items_sum, 0.0)

    diff = abs(items_sum - total_amount)
    confidence = 0.96 if diff <= 0.005 else (0.88 if total_amount and diff / total_amount <= 0.08 else 0.78)
    if warnings:
        confidence = min(confidence, local_result.confidence)  # e.g. prices combined from a poor scan
    if diff > 0.005:
        shown = [f"{value:.2f}".replace(".", ",") for value in (items_sum, total_amount)]
        warnings.append(f"Artikel ergeben {shown[0]} €, auf dem Bon stehen {shown[1]} €: bitte Preise prüfen.")
        confidence = min(confidence, 0.8)

    return ParsedReceipt(
        merchant=merchant,
        receipt_date=receipt_date,
        receipt_time=receipt_time,
        total_amount=total_amount,
        currency=local_result.currency,
        items=ai_items,
        raw_text=local_result.raw_text,
        parser_used=f"hybrid:{config.ai_provider}",
        confidence=confidence,
        warnings=warnings,
        total_detected=local_result.total_detected,
    )
