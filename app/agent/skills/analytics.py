"""Analytics skill: daily close, sales summaries, GST-by-slab.

Dates are interpreted in the shop's local timezone (SAUDAGAR_TZ, default
Asia/Kolkata) and converted to the UTC ISO range used by created_at columns.
"""

from __future__ import annotations

import os
from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

from app.agent.errors import ValidationError
from app.db.connection import open_db


def _tz() -> ZoneInfo:
    return ZoneInfo(os.environ.get("SAUDAGAR_TZ", "Asia/Kolkata"))


def _parse_date(value: str | None, default_today: bool = False) -> date:
    if not value:
        if default_today:
            return datetime.now(_tz()).date()
        raise ValidationError("A date in YYYY-MM-DD form is required.")
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError as exc:
        raise ValidationError(f"Bad date '{value}' — use YYYY-MM-DD.") from exc


def _utc_range(start: date, end_inclusive: date) -> tuple[str, str]:
    """[start 00:00, end+1day 00:00) in shop tz, expressed as UTC ISO strings."""
    tz = _tz()
    start_dt = datetime.combine(start, time.min, tzinfo=tz).astimezone(timezone.utc)
    end_dt = datetime.combine(end_inclusive + timedelta(days=1), time.min, tzinfo=tz).astimezone(
        timezone.utc
    )
    fmt = lambda d: d.isoformat(timespec="seconds")
    return fmt(start_dt), fmt(end_dt)


async def _range_stats(db_path: str, shop_id: str, lo: str, hi: str) -> dict[str, Any]:
    async with open_db(db_path) as conn:
        cur = await conn.execute(
            """SELECT COUNT(*) AS bill_count,
                      COALESCE(SUM(grand_total), 0) AS revenue,
                      COALESCE(SUM(subtotal_taxable), 0) AS taxable,
                      COALESCE(SUM(total_cgst), 0) AS cgst,
                      COALESCE(SUM(total_sgst), 0) AS sgst,
                      COALESCE(SUM(round_off), 0) AS round_off
               FROM bills WHERE shop_id = ? AND created_at >= ? AND created_at < ?""",
            (shop_id, lo, hi),
        )
        head = await cur.fetchone()

        cur = await conn.execute(
            """SELECT payment_mode, COUNT(*) AS n, COALESCE(SUM(grand_total), 0) AS amount
               FROM bills WHERE shop_id = ? AND created_at >= ? AND created_at < ?
               GROUP BY payment_mode ORDER BY amount DESC""",
            (shop_id, lo, hi),
        )
        modes = await cur.fetchall()

        cur = await conn.execute(
            """SELECT bi.product_name,
                      SUM(bi.qty) AS units,
                      SUM(bi.line_total) AS revenue
               FROM bill_items bi JOIN bills b ON b.id = bi.bill_id
               WHERE b.shop_id = ? AND b.created_at >= ? AND b.created_at < ?
               GROUP BY bi.product_name""",
            (shop_id, lo, hi),
        )
        items = [dict(r) for r in await cur.fetchall()]

    bill_count = head["bill_count"]
    revenue = round(head["revenue"], 2)
    total_units = sum(i["units"] for i in items) or 0
    for i in items:
        i["units"] = round(i["units"], 3)
        i["revenue"] = round(i["revenue"], 2)
        i["unit_share_pct"] = round(100 * i["units"] / total_units, 1) if total_units else 0.0
        i["revenue_share_pct"] = round(100 * i["revenue"] / revenue, 1) if revenue else 0.0
    return {
        "bill_count": bill_count,
        "revenue": revenue,
        "taxable": round(head["taxable"], 2),
        "total_cgst": round(head["cgst"], 2),
        "total_sgst": round(head["sgst"], 2),
        "tax_collected": round(head["cgst"] + head["sgst"], 2),
        "round_off": round(head["round_off"], 2),
        "average_bill_value": round(revenue / bill_count, 2) if bill_count else 0.0,
        "payment_split": [
            {"mode": m["payment_mode"], "bills": m["n"], "amount": round(m["amount"], 2)}
            for m in modes
        ],
        "top_items_by_revenue": sorted(items, key=lambda i: -i["revenue"])[:10],
        "top_items_by_units": sorted(items, key=lambda i: -i["units"])[:10],
    }


async def get_daily_close(db_path: str, shop_id: str, date_str: str | None = None) -> dict[str, Any]:
    """End-of-day summary: sales, tax collected, cash/UPI/card split, top items."""
    day = _parse_date(date_str, default_today=True)
    lo, hi = _utc_range(day, day)
    stats = await _range_stats(db_path, shop_id, lo, hi)
    stats["date"] = day.isoformat()
    return stats


async def get_sales_summary(
    db_path: str, shop_id: str, start_date: str, end_date: str
) -> dict[str, Any]:
    """Aggregate stats for an inclusive local-date range (feeds the PPTX deck)."""
    start, end = _parse_date(start_date), _parse_date(end_date)
    if end < start:
        raise ValidationError("end_date is before start_date.")
    lo, hi = _utc_range(start, end)
    stats = await _range_stats(db_path, shop_id, lo, hi)

    # Per-day revenue series for trend context. Fetch every bill in the range
    # once and bucket by shop-local date in Python — one connection, one query,
    # instead of reopening the DB per day (which for a quarterly range was N
    # connection setups).
    tz = _tz()
    daily_map = {(start + timedelta(days=i)).isoformat(): [0.0, 0]
                 for i in range((end - start).days + 1)}
    async with open_db(db_path) as conn:
        cur = await conn.execute(
            """SELECT created_at, grand_total FROM bills
               WHERE shop_id = ? AND created_at >= ? AND created_at < ?""",
            (shop_id, lo, hi),
        )
        for r in await cur.fetchall():
            local_day = datetime.fromisoformat(r["created_at"]).astimezone(tz).date().isoformat()
            if local_day in daily_map:
                daily_map[local_day][0] += r["grand_total"]
                daily_map[local_day][1] += 1
    daily = [{"date": d, "revenue": round(rev, 2), "bills": n}
             for d, (rev, n) in daily_map.items()]

    stats["start_date"] = start.isoformat()
    stats["end_date"] = end.isoformat()
    stats["daily_revenue"] = daily
    return stats


async def get_reorder_recommendations(
    db_path: str, shop_id: str, days_ahead: int = 7, window_days: int = 30
) -> dict[str, Any]:
    """Reorder suggestions from recent sales velocity (read-only).

    For each SKU: velocity = units sold over the last `window_days` ÷ window;
    days_of_stock = qty_on_hand ÷ velocity. Flags items predicted to run out
    within `days_ahead` (or already at/below reorder level), and suggests an
    order quantity to cover the next `window_days` above the reorder level.
    """
    if days_ahead <= 0 or window_days <= 0:
        raise ValidationError("days_ahead and window_days must be > 0.")
    tz = _tz()
    now = datetime.now(tz)
    since = (now - timedelta(days=window_days)).astimezone(timezone.utc).isoformat(timespec="seconds")
    async with open_db(db_path) as conn:
        cur = await conn.execute(
            """SELECT p.id, p.name, p.unit, p.qty_on_hand, p.reorder_level, p.cost_price,
                      COALESCE(-SUM(CASE WHEN sm.reason='bill_finalize' AND sm.created_at >= ?
                               THEN sm.delta ELSE 0 END), 0) AS sold
               FROM products p
               LEFT JOIN stock_movements sm ON sm.product_id = p.id
               WHERE p.shop_id = ?
               GROUP BY p.id ORDER BY p.name COLLATE NOCASE""",
            (since, shop_id),
        )
        rows = await cur.fetchall()

    recs = []
    for r in rows:
        sold = float(r["sold"])
        qty = float(r["qty_on_hand"])
        reorder = float(r["reorder_level"])
        velocity = sold / window_days  # units/day
        if velocity > 0:
            days_left = qty / velocity
        else:
            days_left = float("inf")
        needs = (velocity > 0 and days_left <= days_ahead) or qty <= reorder
        if not needs:
            continue
        # Cover the next window above the reorder cushion.
        target = velocity * window_days + reorder
        suggested = max(0.0, round(target - qty, 2))
        recs.append({
            "name": r["name"], "unit": r["unit"],
            "qty_on_hand": qty, "reorder_level": reorder,
            "units_sold_window": round(sold, 3),
            "daily_velocity": round(velocity, 3),
            "days_of_stock_left": (round(days_left, 1) if days_left != float("inf") else None),
            "suggested_order_qty": suggested,
            "est_cost": round(suggested * float(r["cost_price"]), 2),
        })
    recs.sort(key=lambda x: (x["days_of_stock_left"] is None, x["days_of_stock_left"] or 0))
    return {
        "window_days": window_days,
        "days_ahead": days_ahead,
        "recommendations": recs,
        "count": len(recs),
        "est_total_reorder_cost": round(sum(x["est_cost"] for x in recs), 2),
    }


async def get_gst_collected(
    db_path: str, shop_id: str, start_date: str, end_date: str
) -> dict[str, Any]:
    """CGST/SGST breakdown by GST slab for the range."""
    start, end = _parse_date(start_date), _parse_date(end_date)
    if end < start:
        raise ValidationError("end_date is before start_date.")
    lo, hi = _utc_range(start, end)
    async with open_db(db_path) as conn:
        cur = await conn.execute(
            """SELECT bi.gst_rate,
                      COALESCE(SUM(bi.taxable_value), 0) AS taxable,
                      COALESCE(SUM(bi.cgst_amount), 0) AS cgst,
                      COALESCE(SUM(bi.sgst_amount), 0) AS sgst
               FROM bill_items bi JOIN bills b ON b.id = bi.bill_id
               WHERE b.shop_id = ? AND b.created_at >= ? AND b.created_at < ?
               GROUP BY bi.gst_rate ORDER BY bi.gst_rate""",
            (shop_id, lo, hi),
        )
        rows = await cur.fetchall()
    slabs = [
        {"gst_rate": float(r["gst_rate"]), "taxable": round(r["taxable"], 2),
         "cgst": round(r["cgst"], 2), "sgst": round(r["sgst"], 2),
         "total_tax": round(r["cgst"] + r["sgst"], 2)}
        for r in rows
    ]
    return {
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "slabs": slabs,
        "total_cgst": round(sum(s["cgst"] for s in slabs), 2),
        "total_sgst": round(sum(s["sgst"] for s in slabs), 2),
        "total_tax": round(sum(s["total_tax"] for s in slabs), 2),
    }
