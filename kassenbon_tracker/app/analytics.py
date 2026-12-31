"""Analytics engine computing cost timelines, weekly/monthly/yearly averages, category & item breakdowns."""

from __future__ import annotations

import calendar
import re
from collections import defaultdict
from datetime import date, timedelta
from typing import Any

from app.categorizer import CATEGORY_COLORS, CATEGORY_ICONS
from app.database import Database

MONTH_NAMES_DE = [
    "",
    "Jan",
    "Feb",
    "Mär",
    "Apr",
    "Mai",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Okt",
    "Nov",
    "Dez",
]


def _parse_iso(d: str) -> date:
    try:
        return date.fromisoformat(d[:10])
    except ValueError:
        return date.today()


def _iso_week_key(dt: date) -> str:
    iso = dt.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def _iso_week_label(key: str) -> str:
    year_s, week_s = key.split("-W")
    return f"KW {int(week_s):02d}/{year_s[2:]}"


def _month_key(dt: date) -> str:
    return f"{dt.year}-{dt.month:02d}"


def _month_label(key: str) -> str:
    y, m = key.split("-")
    return f"{MONTH_NAMES_DE[int(m)]} {y}"


def _iter_week_keys(start_dt: date, end_dt: date) -> list[str]:
    # Move to Monday of start_dt's ISO week
    curr = start_dt - timedelta(days=start_dt.weekday())
    end_mon = end_dt - timedelta(days=end_dt.weekday())
    keys: list[str] = []
    while curr <= end_mon:
        k = _iso_week_key(curr)
        if not keys or keys[-1] != k:
            keys.append(k)
        curr += timedelta(days=7)
    return keys


def _iter_month_keys(start_dt: date, end_dt: date) -> list[str]:
    y, m = start_dt.year, start_dt.month
    keys: list[str] = []
    while (y, m) <= (end_dt.year, end_dt.month):
        keys.append(f"{y}-{m:02d}")
        m += 1
        if m > 12:
            m = 1
            y += 1
    return keys


def _iter_year_keys(start_dt: date, end_dt: date) -> list[str]:
    return [str(y) for y in range(start_dt.year, end_dt.year + 1)]


def _elapsed_periods(keys: list[str], current_key: str, elapsed_share: float) -> float:
    """Number of periods, counting the running one only as far as it has elapsed (at least 1 in total)."""
    if not keys:
        return 0.0
    count = float(len(keys))
    if keys[-1] == current_key:
        count += elapsed_share - 1.0
    return max(count, 1.0)


def _article_histories(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Price development per article (same name, unit and merchant) from chronologically sorted entries."""
    articles: dict[tuple[str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for e in entries:
        if float(e["unit_price"]) > 0:
            name = re.sub(r"\s+", " ", e["raw_name"]).strip(" *").lower()
            articles[(name, e["unit"], e["merchant"])].append(e)
    result = []
    for (_name, unit, merchant), rows in articles.items():
        first, last = float(rows[0]["unit_price"]), float(rows[-1]["unit_price"])
        result.append(
            {
                "name": rows[-1]["raw_name"].strip(" *"),
                "merchant": merchant,
                "unit": unit,
                "purchase_count": len(rows),
                "total": round(sum(float(r["total_price"]) for r in rows), 2),
                "price_trend_pct": round((last - first) / first * 100.0, 1) if len(rows) >= 2 else None,
                "price_history": [
                    {
                        "date": r["receipt_date"],
                        "unit_price": round(float(r["unit_price"]), 2),
                        "quantity": round(float(r["quantity"]), 3),
                        "total_price": round(float(r["total_price"]), 2),
                        "merchant": r["merchant"],
                        "raw_name": r["raw_name"],
                    }
                    for r in rows[-20:]
                ],
            }
        )
    result.sort(key=lambda a: (-a["purchase_count"], -a["total"]))
    return result


def _combined_trend(articles: list[dict[str, Any]]) -> float | None:
    """Average price change of the articles bought repeatedly, weighted by the money spent on them."""
    repeated = [a for a in articles if a["price_trend_pct"] is not None and a["total"] > 0]
    weight = sum(a["total"] for a in repeated)
    return round(sum(a["price_trend_pct"] * a["total"] for a in repeated) / weight, 1) if weight else None


def build_dashboard_analytics(
    db: Database,
    currency: str = "EUR",
    start_date: str | None = None,
    end_date: str | None = None,
    merchant: str | None = None,
    category: str | None = None,
    granularity: str = "monthly",  # weekly | monthly | yearly
) -> dict[str, Any]:
    """Compute complete cost overview, averages, timelines, category/merchant/product breakdowns."""
    receipts = db.list_receipts(start_date=start_date, end_date=end_date, merchant=merchant, limit=5000)
    items = db.get_all_items_with_receipts(
        start_date=start_date, end_date=end_date, merchant=merchant, category=category
    )

    # If filtering by category, compute receipt totals restricted to that category's items
    receipt_totals_by_id: dict[int, float] = {}
    receipt_meta: dict[int, dict[str, Any]] = {}
    for r in receipts:
        receipt_meta[r["id"]] = r
        receipt_totals_by_id[r["id"]] = float(r["total_amount"])

    if category:
        filtered_totals: dict[int, float] = defaultdict(float)
        for it in items:
            filtered_totals[it["receipt_id"]] += float(it["total_price"])
        active_receipts = [
            {**receipt_meta[rid], "total_amount": round(tot, 2)}
            for rid, tot in filtered_totals.items()
            if rid in receipt_meta
        ]
    else:
        active_receipts = receipts

    today = date.today()
    curr_week_key = _iso_week_key(today)
    curr_month_key = _month_key(today)
    prev_month_dt = (today.replace(day=1) - timedelta(days=1))
    prev_month_key = _month_key(prev_month_dt)
    curr_year_key = str(today.year)

    total_spend = round(sum(float(r["total_amount"]) for r in active_receipts), 2)
    receipt_count = len(active_receipts)
    item_count = len(items)
    avg_per_receipt = round(total_spend / receipt_count, 2) if receipt_count else 0.0

    # Period sums
    weekly_sums: dict[str, float] = defaultdict(float)
    monthly_sums: dict[str, float] = defaultdict(float)
    yearly_sums: dict[str, float] = defaultdict(float)
    period_receipt_counts: dict[str, int] = defaultdict(int)
    period_item_counts: dict[str, int] = defaultdict(int)
    period_categories: dict[str, dict[str, float]] = defaultdict(lambda: defaultdict(float))

    dates: list[date] = []
    for r in active_receipts:
        dt = _parse_iso(r["receipt_date"])
        dates.append(dt)
        amt = float(r["total_amount"])
        wk = _iso_week_key(dt)
        mk = _month_key(dt)
        yk = str(dt.year)
        weekly_sums[wk] += amt
        monthly_sums[mk] += amt
        yearly_sums[yk] += amt

        bucket = wk if granularity == "weekly" else (yk if granularity == "yearly" else mk)
        period_receipt_counts[bucket] += 1

    # Item-level period categories & counts
    for it in items:
        dt = _parse_iso(it["receipt_date"])
        bucket = (
            _iso_week_key(dt)
            if granularity == "weekly"
            else (str(dt.year) if granularity == "yearly" else _month_key(dt))
        )
        period_item_counts[bucket] += 1
        period_categories[bucket][it["category"]] += float(it["total_price"])

    # Compute continuous calendar span for honest weekly/monthly/yearly averages
    if dates:
        min_dt = min(dates)
        max_dt = max(dates)
        all_week_keys = _iter_week_keys(min_dt, max_dt)
        all_month_keys = _iter_month_keys(min_dt, max_dt)
        all_year_keys = _iter_year_keys(min_dt, max_dt)
    else:
        min_dt = max_dt = today
        all_week_keys = []
        all_month_keys = []
        all_year_keys = []

    num_weeks = max(len(all_week_keys), 1) if dates else 0
    num_months = max(len(all_month_keys), 1) if dates else 0
    num_years = max(len(all_year_keys), 1) if dates else 0

    # The running week and month count only as far as they have elapsed. Counting them in full would make the
    # averages drop at the beginning of every month.
    days_in_month = calendar.monthrange(today.year, today.month)[1]
    elapsed_weeks = _elapsed_periods(all_week_keys, curr_week_key, today.isoweekday() / 7)
    elapsed_months = _elapsed_periods(all_month_keys, curr_month_key, today.day / days_in_month)

    weekly_avg = round(total_spend / elapsed_weeks, 2) if elapsed_weeks else 0.0
    monthly_avg = round(total_spend / elapsed_months, 2) if elapsed_months else 0.0
    # Always 12 average months. Dividing by calendar years would halve the value whenever 12 months of data
    # happen to touch two years.
    yearly_is_projected = num_months < 12 and num_months > 0
    yearly_avg = round(total_spend / elapsed_months * 12.0, 2) if elapsed_months else 0.0

    current_week_total = round(weekly_sums.get(curr_week_key, 0.0), 2)
    current_month_total = round(monthly_sums.get(curr_month_key, 0.0), 2)
    previous_month_total = round(monthly_sums.get(prev_month_key, 0.0), 2)
    current_year_total = round(yearly_sums.get(curr_year_key, 0.0), 2)

    # Fair comparison: the running month against the same days of the previous month
    month_complete = today.day == days_in_month
    previous_month_to_date = round(
        sum(
            float(r["total_amount"])
            for r in active_receipts
            if r["receipt_date"].startswith(prev_month_key)
            and (month_complete or _parse_iso(r["receipt_date"]).day <= today.day)
        ),
        2,
    )
    if previous_month_to_date > 0:
        mom_pct = round(((current_month_total - previous_month_to_date) / previous_month_to_date) * 100.0, 1)
    else:
        mom_pct = None

    # Build timeline series for requested granularity
    if granularity == "weekly":
        timeline_keys = all_week_keys
        sums_map = weekly_sums
        label_fn = _iso_week_label
        timeline_avg = weekly_avg
    elif granularity == "yearly":
        timeline_keys = all_year_keys
        sums_map = yearly_sums
        label_fn = lambda k: k
        timeline_avg = round(total_spend / num_years, 2) if num_years else 0.0
    else:
        timeline_keys = all_month_keys
        sums_map = monthly_sums
        label_fn = _month_label
        timeline_avg = monthly_avg

    timeline: list[dict[str, Any]] = []
    for k in timeline_keys:
        cats_clean = {
            c: round(v, 2)
            for c, v in sorted(period_categories[k].items(), key=lambda kv: -kv[1])
            if abs(v) >= 0.005
        }
        timeline.append(
            {
                "period": k,
                "label": label_fn(k),
                "total": round(sums_map.get(k, 0.0), 2),
                "receipt_count": period_receipt_counts.get(k, 0),
                "item_count": period_item_counts.get(k, 0),
                "categories": cats_clean,
            }
        )

    # Category breakdown (from items)
    cat_totals: dict[str, float] = defaultdict(float)
    cat_item_counts: dict[str, int] = defaultdict(int)
    cat_receipt_ids: dict[str, set[int]] = defaultdict(set)
    for it in items:
        cat = it["category"]
        cat_totals[cat] += float(it["total_price"])
        cat_item_counts[cat] += 1
        cat_receipt_ids[cat].add(it["receipt_id"])

    positive_cat_sum = sum(v for v in cat_totals.values() if v > 0)
    categories_breakdown: list[dict[str, Any]] = []
    for cat, tot in sorted(cat_totals.items(), key=lambda kv: -kv[1]):
        tot_r = round(tot, 2)
        share = round((tot / positive_cat_sum) * 100.0, 1) if (positive_cat_sum > 0 and tot > 0) else 0.0
        categories_breakdown.append(
            {
                "category": cat,
                "total": tot_r,
                "share_pct": share,
                "item_count": cat_item_counts[cat],
                "receipt_count": len(cat_receipt_ids[cat]),
                "avg_per_week": round(tot / elapsed_weeks, 2) if elapsed_weeks else 0.0,
                "avg_per_month": round(tot / elapsed_months, 2) if elapsed_months else 0.0,
                "color": CATEGORY_COLORS.get(cat, "#94a3b8"),
                "icon": CATEGORY_ICONS.get(cat, "📦"),
            }
        )

    # Merchant breakdown
    merch_totals: dict[str, float] = defaultdict(float)
    merch_counts: dict[str, int] = defaultdict(int)
    for r in active_receipts:
        m = r["merchant"]
        merch_totals[m] += float(r["total_amount"])
        merch_counts[m] += 1

    merchants_breakdown = [
        {
            "merchant": m,
            "total": round(tot, 2),
            "receipt_count": merch_counts[m],
            "avg_receipt": round(tot / merch_counts[m], 2) if merch_counts[m] else 0.0,
            "share_pct": round((tot / total_spend) * 100.0, 1) if total_spend > 0 else 0.0,
        }
        for m, tot in sorted(merch_totals.items(), key=lambda kv: -kv[1])
    ]

    # Product group breakdown (with price history & trend)
    group_entries: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for it in items:
        group_entries[it["product_group"]].append(it)

    products_breakdown: list[dict[str, Any]] = []
    for grp, entries in group_entries.items():
        # Sort chronologically for price trend
        entries_sorted = sorted(entries, key=lambda e: (e["receipt_date"], e["id"]))
        tot = round(sum(float(e["total_price"]) for e in entries_sorted), 2)
        qty_sum = round(sum(float(e["quantity"]) for e in entries_sorted), 2)
        unit_prices = [float(e["unit_price"]) for e in entries_sorted if float(e["unit_price"]) > 0]
        avg_up = round(sum(unit_prices) / len(unit_prices), 2) if unit_prices else 0.0
        min_up = round(min(unit_prices), 2) if unit_prices else 0.0
        max_up = round(max(unit_prices), 2) if unit_prices else 0.0
        articles = _article_histories(entries_sorted)
        last_up = unit_prices[-1] if unit_prices else 0.0
        # Most frequent category for this group
        cat_freq: dict[str, int] = defaultdict(int)
        for e in entries_sorted:
            cat_freq[e["category"]] += 1
        main_cat = max(cat_freq.items(), key=lambda kv: kv[1])[0]
        merchants_set = sorted({e["merchant"] for e in entries_sorted})
        raw_variants = sorted({e["raw_name"] for e in entries_sorted})[:6]

        products_breakdown.append(
            {
                "product_group": grp,
                "category": main_cat,
                "category_color": CATEGORY_COLORS.get(main_cat, "#94a3b8"),
                "total": tot,
                "purchase_count": len(entries_sorted),
                "total_quantity": qty_sum,
                "avg_unit_price": avg_up,
                "min_unit_price": min_up,
                "max_unit_price": max_up,
                "last_unit_price": last_up,
                "price_trend_pct": _combined_trend(articles),
                "articles": articles,
                "last_date": entries_sorted[-1]["receipt_date"],
                "merchants": merchants_set,
                "variants": raw_variants,
            }
        )
    products_breakdown.sort(key=lambda p: -p["total"])

    # Latest receipt summary (for HA sensor & dashboard)
    latest_receipt = None
    if active_receipts:
        r0 = active_receipts[0]
        latest_receipt = {
            "id": r0["id"],
            "merchant": r0["merchant"],
            "receipt_date": r0["receipt_date"],
            "total_amount": round(float(r0["total_amount"]), 2),
            "item_count": r0.get("item_count", 0),
        }

    # Current-month category breakdown (useful for HA sensor)
    current_month_categories: dict[str, float] = defaultdict(float)
    for it in items:
        if it["receipt_date"].startswith(curr_month_key):
            current_month_categories[it["category"]] += float(it["total_price"])
    current_month_categories_clean = {
        k: round(v, 2) for k, v in sorted(current_month_categories.items(), key=lambda kv: -kv[1])
    }

    return {
        "currency": currency,
        "granularity": granularity,
        "date_range": {
            "first_date": min_dt.isoformat() if dates else None,
            "last_date": max_dt.isoformat() if dates else None,
            "weeks_covered": num_weeks,
            "months_covered": num_months,
            "years_covered": num_years,
        },
        "kpis": {
            "total_spend": total_spend,
            "receipt_count": receipt_count,
            "item_count": item_count,
            "avg_per_receipt": avg_per_receipt,
            "current_week_total": current_week_total,
            "current_month_total": current_month_total,
            "previous_month_total": previous_month_total,
            "previous_month_to_date": previous_month_to_date,
            "month_over_month_pct": mom_pct,
            "current_year_total": current_year_total,
            "weekly_average": weekly_avg,
            "monthly_average": monthly_avg,
            "yearly_average": yearly_avg,
            "yearly_is_projected": yearly_is_projected,
        },
        "timeline": {
            "granularity": granularity,
            "average": timeline_avg,
            "points": timeline,
        },
        "categories": categories_breakdown,
        "current_month_categories": current_month_categories_clean,
        "merchants": merchants_breakdown,
        "products": products_breakdown,
        "latest_receipt": latest_receipt,
    }
