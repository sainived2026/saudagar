"""Inventory skill: product catalog, stock receipts, stock queries.

Grounding rule (§6.1): these functions are the only entry points into product
data. Prices, GST rates, and stock numbers the agent states must come from a
return value here — never from the model's own knowledge.
"""

from __future__ import annotations

import difflib
import re
from decimal import Decimal
from typing import Any

from app.agent.errors import (
    AmbiguousProductError,
    BelowCostError,
    UnknownProductError,
    ValidationError,
)
from app.db.connection import immediate, new_id, open_db, utc_now_iso

ALLOWED_UNITS = ("kg", "g", "l", "ml", "packet", "dozen", "piece")

# Pure filler — always dropped from a product query.
_FILLER = {"of", "the", "a", "an", "x"}

# Unit words — dropped ONLY when they follow a quantity ("2 packets" → unit),
# never when standalone, so a brand letter like the "G" in "Parle G" survives.
_UNIT_WORDS = {
    "packet", "packets", "pack", "packs", "pkt", "kg", "kgs", "g", "gm", "gms",
    "gram", "grams", "l", "ltr", "litre", "liter", "ml", "piece", "pieces",
    "pcs", "pc", "dozen",
}
_NUM_RE = re.compile(r"^\d+(\.\d+)?$")


def D(value: Any) -> Decimal:
    """Decimal via str() so SQLite REALs round-trip to their intended value."""
    return Decimal(str(value))


def _product_dict(row) -> dict[str, Any]:
    return {
        "id": row["id"],
        "name": row["name"],
        "brand": row["brand"],
        "hsn_code": row["hsn_code"],
        "unit": row["unit"],
        "is_loose": bool(row["is_loose"]),
        "gst_rate": float(row["gst_rate"]),
        "cost_price": float(row["cost_price"]),
        "mrp": float(row["mrp"]),
        "qty_on_hand": float(row["qty_on_hand"]),
        "reorder_level": float(row["reorder_level"]),
    }


def _normalize(text: str) -> str:
    text = re.sub(r"[^a-z0-9\s]", " ", text.lower())
    return re.sub(r"\s+", " ", text).strip()


def _query_tokens(text: str) -> list[str]:
    """Meaningful tokens for matching. Drops filler and bare quantities, and
    drops a unit word only when it directly follows a number ("2 packets" →
    the unit is noise) — a standalone unit-looking token is kept, so the "G"
    in "Parle G" is treated as a brand token, not grams."""
    raw = _normalize(text).split()
    out: list[str] = []
    prev_num = False
    for tok in raw:
        if _NUM_RE.match(tok):          # bare quantity like "2" or "1.5"
            prev_num = True
            continue
        if tok in _FILLER:
            prev_num = False
            continue
        if tok in _UNIT_WORDS and prev_num:   # unit right after a quantity
            prev_num = False
            continue
        out.append(tok)                 # keep everything else (incl. "5kg", "g")
        prev_num = False
    return out or raw


def _score(query: str, row) -> float:
    hay = _normalize(f"{row['name']} {row['brand'] or ''}")
    q_tokens = _query_tokens(query)
    if not q_tokens:
        return 0.0
    q = " ".join(q_tokens)
    if q == _normalize(row["name"]):
        return 1.0
    matched = sum(1 for t in q_tokens if t in hay)
    frac = matched / len(q_tokens)
    ratio = difflib.SequenceMatcher(None, q, _normalize(row["name"])).ratio()
    if frac == 1.0:
        return 0.8 + 0.2 * ratio
    return max(ratio, 0.55 * frac + 0.45 * ratio)


async def resolve_product(db_path: str, shop_id: str, free_text: str) -> dict[str, Any]:
    """Fuzzy-match free text against the catalog.

    Returns {"status": "resolved", "product": {...}} on a confident unique
    match, {"status": "ambiguous", "candidates": [...]} when several SKUs
    plausibly match (the agent must ask the owner which one — the tool never
    guesses), or {"status": "not_found", "suggestions": [...]}.
    """
    free_text = (free_text or "").strip()
    if not free_text:
        raise ValidationError("Empty product reference.")
    async with open_db(db_path) as conn:
        # Direct id reference (e.g. from a prior resolve/candidate list).
        cur = await conn.execute(
            "SELECT * FROM products WHERE shop_id = ? AND id = ?", (shop_id, free_text)
        )
        row = await cur.fetchone()
        if row:
            return {"status": "resolved", "product": _product_dict(row)}
        cur = await conn.execute("SELECT * FROM products WHERE shop_id = ?", (shop_id,))
        rows = await cur.fetchall()

    scored = sorted(
        ((_score(free_text, r), r) for r in rows), key=lambda t: t[0], reverse=True
    )
    candidates = [(s, r) for s, r in scored if s >= 0.55]
    if not candidates:
        suggestions = [_product_dict(r) for s, r in scored[:3] if s >= 0.35]
        return {"status": "not_found", "query": free_text, "suggestions": suggestions}
    top_score = candidates[0][0]
    runner_up = candidates[1][0] if len(candidates) > 1 else 0.0
    if len(candidates) == 1 or (top_score >= 0.95 and top_score - runner_up >= 0.2):
        return {"status": "resolved", "product": _product_dict(candidates[0][1])}
    return {
        "status": "ambiguous",
        "query": free_text,
        "candidates": [_product_dict(r) for _, r in candidates[:5]],
    }


async def resolve_product_strict(db_path: str, shop_id: str, product_ref: str) -> dict[str, Any]:
    """Resolve or raise — used by tools that need exactly one product."""
    result = await resolve_product(db_path, shop_id, product_ref)
    if result["status"] == "resolved":
        return result["product"]
    if result["status"] == "ambiguous":
        raise AmbiguousProductError(
            f"'{product_ref}' matches multiple products — ask the owner which one.",
            {"candidates": result["candidates"]},
        )
    raise UnknownProductError(
        f"No product in the catalog matches '{product_ref}'. "
        "Never invent a product — offer to add it with add_or_update_product.",
        {"suggestions": result.get("suggestions", [])},
    )


def _check_below_cost(name: str, mrp: Decimal, gst_rate: Decimal, cost_price: Decimal) -> None:
    """MRP is GST-inclusive; cost_price is ex-GST. Compare ex-GST vs ex-GST (§6.7)."""
    ex_gst_unit = mrp / (Decimal(1) + gst_rate / Decimal(100))
    if ex_gst_unit < cost_price:
        raise BelowCostError(
            f"Refusing: '{name}' would sell below cost. "
            f"Ex-GST selling price {ex_gst_unit.quantize(Decimal('0.01'))} < cost {cost_price}.",
            {
                "product_name": name,
                "ex_gst_selling_price": float(ex_gst_unit.quantize(Decimal("0.01"))),
                "cost_price": float(cost_price),
                "mrp": float(mrp),
                "gst_rate": float(gst_rate),
            },
        )


async def add_or_update_product(
    db_path: str,
    shop_id: str,
    name: str,
    hsn_code: str,
    unit: str,
    is_loose: bool,
    gst_rate: float,
    cost_price: float,
    mrp: float,
    reorder_level: float = 0,
    brand: str | None = None,
) -> dict[str, Any]:
    """Create a product, or update prices/attributes of an existing one (by name)."""
    name = (name or "").strip()
    if not name:
        raise ValidationError("Product name is required.")
    if unit not in ALLOWED_UNITS:
        raise ValidationError(f"Unit must be one of {ALLOWED_UNITS}, got '{unit}'.")
    gst, cost, price = D(gst_rate), D(cost_price), D(mrp)
    if gst < 0 or cost < 0 or price <= 0 or D(reorder_level) < 0:
        raise ValidationError("gst_rate/cost_price/reorder_level must be >= 0 and mrp > 0.")
    _check_below_cost(name, price, gst, cost)

    async with open_db(db_path) as conn:
        async with immediate(conn):
            cur = await conn.execute(
                "SELECT * FROM products WHERE shop_id = ? AND name = ? COLLATE NOCASE",
                (shop_id, name),
            )
            existing = await cur.fetchone()
            if existing:
                await conn.execute(
                    """UPDATE products SET brand=?, hsn_code=?, unit=?, is_loose=?,
                       gst_rate=?, cost_price=?, mrp=?, reorder_level=? WHERE id=?""",
                    (brand, hsn_code, unit, int(bool(is_loose)), str(gst), str(cost),
                     str(price), str(D(reorder_level)), existing["id"]),
                )
                product_id, created = existing["id"], False
            else:
                product_id, created = new_id(), True
                await conn.execute(
                    """INSERT INTO products
                       (id, shop_id, name, brand, hsn_code, unit, is_loose,
                        gst_rate, cost_price, mrp, qty_on_hand, reorder_level)
                       VALUES (?,?,?,?,?,?,?,?,?,?,0,?)""",
                    (product_id, shop_id, name, brand, hsn_code, unit,
                     int(bool(is_loose)), str(gst), str(cost), str(price),
                     str(D(reorder_level))),
                )
            cur = await conn.execute("SELECT * FROM products WHERE id = ?", (product_id,))
            row = await cur.fetchone()
    return {"created": created, "product": _product_dict(row)}


async def receive_stock(
    db_path: str,
    shop_id: str,
    product_ref: str,
    qty: float,
    cost_price: float | None = None,
) -> dict[str, Any]:
    """Log a stock receipt: append a stock_movements row and bump qty_on_hand
    in the same transaction. Optionally updates cost_price."""
    quantity = D(qty)
    if quantity <= 0:
        raise ValidationError("Received quantity must be > 0.")
    product = await resolve_product_strict(db_path, shop_id, product_ref)

    warning = None
    async with open_db(db_path) as conn:
        async with immediate(conn):
            movement_id = new_id()
            await conn.execute(
                """INSERT INTO stock_movements (id, product_id, delta, reason, ref_id, created_at)
                   VALUES (?,?,?,?,?,?)""",
                (movement_id, product["id"], str(quantity), "receive_stock", None, utc_now_iso()),
            )
            if cost_price is not None:
                new_cost = D(cost_price)
                if new_cost < 0:
                    raise ValidationError("cost_price must be >= 0.")
                await conn.execute(
                    "UPDATE products SET cost_price = ? WHERE id = ?",
                    (str(new_cost), product["id"]),
                )
                ex_gst = D(product["mrp"]) / (Decimal(1) + D(product["gst_rate"]) / Decimal(100))
                if ex_gst < new_cost:
                    warning = (
                        f"New cost {new_cost} exceeds the ex-GST selling price "
                        f"{ex_gst.quantize(Decimal('0.01'))} — selling at the current MRP "
                        f"would be below cost and will be refused. Consider raising the MRP."
                    )
            await conn.execute(
                "UPDATE products SET qty_on_hand = qty_on_hand + ? WHERE id = ?",
                (str(quantity), product["id"]),
            )
            cur = await conn.execute("SELECT * FROM products WHERE id = ?", (product["id"],))
            row = await cur.fetchone()
    result = {"movement_id": movement_id, "received_qty": float(quantity),
              "product": _product_dict(row)}
    if warning:
        result["warning"] = warning
    return result


async def get_stock_level(db_path: str, shop_id: str, product_ref: str) -> dict[str, Any]:
    """Current stock for one product (raises AmbiguousProductError so the agent asks)."""
    product = await resolve_product_strict(db_path, shop_id, product_ref)
    return {
        "product": product,
        "low_stock": product["qty_on_hand"] <= product["reorder_level"],
    }


async def list_catalog(db_path: str, shop_id: str) -> dict[str, Any]:
    """The full product catalog with prices and stock, alphabetical."""
    async with open_db(db_path) as conn:
        cur = await conn.execute(
            "SELECT * FROM products WHERE shop_id = ? ORDER BY name COLLATE NOCASE",
            (shop_id,),
        )
        rows = await cur.fetchall()
    return {"products": [_product_dict(r) for r in rows], "count": len(rows)}


async def list_low_stock(db_path: str, shop_id: str) -> dict[str, Any]:
    """Everything at/below its reorder level."""
    async with open_db(db_path) as conn:
        cur = await conn.execute(
            """SELECT * FROM products
               WHERE shop_id = ? AND qty_on_hand <= reorder_level
               ORDER BY (qty_on_hand - reorder_level) ASC""",
            (shop_id,),
        )
        rows = await cur.fetchall()
    return {"low_stock": [_product_dict(r) for r in rows], "count": len(rows)}


async def adjust_stock(
    db_path: str, shop_id: str, product_ref: str, delta: float, note: str
) -> dict[str, Any]:
    """Auditable correction (spoilage, count fix). Deleting stock rows outright
    is refused by design — adjustments leave a trail (§6.7)."""
    change = D(delta)
    if change == 0:
        raise ValidationError("Adjustment delta cannot be zero.")
    if not (note or "").strip():
        raise ValidationError("An adjustment needs a reason/note for the audit trail.")
    product = await resolve_product_strict(db_path, shop_id, product_ref)
    async with open_db(db_path) as conn:
        async with immediate(conn):
            cur = await conn.execute(
                "SELECT qty_on_hand FROM products WHERE id = ?", (product["id"],)
            )
            current = D((await cur.fetchone())["qty_on_hand"])
            if current + change < 0:
                raise ValidationError(
                    f"Adjustment would make stock negative ({current} {change:+})."
                )
            await conn.execute(
                """INSERT INTO stock_movements (id, product_id, delta, reason, ref_id, created_at)
                   VALUES (?,?,?,?,?,?)""",
                (new_id(), product["id"], str(change), "adjustment", note, utc_now_iso()),
            )
            await conn.execute(
                "UPDATE products SET qty_on_hand = qty_on_hand + ? WHERE id = ?",
                (str(change), product["id"]),
            )
            cur = await conn.execute("SELECT * FROM products WHERE id = ?", (product["id"],))
            row = await cur.fetchone()
    return {"product": _product_dict(row), "adjustment": float(change), "note": note}
