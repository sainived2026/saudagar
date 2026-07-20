"""Billing skill: multi-turn draft bills and the finalize transaction.

Hard parts implemented here (build prompt §6):
  6.2 Oversell guard — finalize re-reads qty_on_hand inside BEGIN IMMEDIATE and
      rolls the whole bill back with EVERY shortfall listed at once.
  6.3 GST — MRP is GST-inclusive; Decimal + ROUND_HALF_UP; cgst+sgst == tax
      exactly (sgst is the remainder); explicit round_off to the nearest rupee.
  6.4 Multi-turn — drafts are the scratch pad; stock is untouched until
      finalize commits; an abandoned draft costs nothing.
  6.5 Business idempotency — finalize checks idempotency_keys first and writes
      the key + result in the SAME transaction as the bill, so a crash between
      "committed" and "responded" cannot double-bill on retry.
  6.6 Concurrency — BEGIN IMMEDIATE holds SQLite's reserved lock, so two
      concurrent finalizes (or finalize vs receive_stock) serialize; invoice_no
      = MAX+1 computed inside the same lock can never collide.
"""

from __future__ import annotations

import json
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from app.agent.errors import (
    BelowCostError,
    DraftNotFoundError,
    EmptyDraftError,
    MissingPaymentModeError,
    OversellError,
    UnknownKhataCustomerError,
    ValidationError,
)
from app.agent.skills.inventory import D, resolve_product_strict
from app.db.connection import immediate, new_id, open_db, utc_now_iso

PAYMENT_MODES = ("cash", "upi", "card", "khata")
_CENT = Decimal("0.01")
_RUPEE = Decimal("1")


def q2(value: Decimal) -> Decimal:
    return value.quantize(_CENT, rounding=ROUND_HALF_UP)


def compute_line_item(qty: Decimal, mrp: Decimal, gst_rate: Decimal) -> dict[str, Decimal]:
    """GST split for one line. MRP is GST-inclusive (§6.3).

    taxable = round(line_total / (1 + rate/100), 2)   ROUND_HALF_UP
    tax     = line_total - taxable
    cgst    = round(tax / 2, 2)
    sgst    = tax - cgst        # remainder, so cgst + sgst == tax exactly
    """
    line_total = q2(qty * mrp)
    if gst_rate == 0:
        return {
            "line_total": line_total,
            "taxable_value": line_total,
            "tax_amount": Decimal("0.00"),
            "cgst": Decimal("0.00"),
            "sgst": Decimal("0.00"),
        }
    taxable = q2(line_total / (Decimal(1) + gst_rate / Decimal(100)))
    tax = line_total - taxable
    cgst = q2(tax / 2)
    sgst = tax - cgst
    return {
        "line_total": line_total,
        "taxable_value": taxable,
        "tax_amount": tax,
        "cgst": cgst,
        "sgst": sgst,
    }


def compute_bill_totals(lines: list[dict[str, Decimal]]) -> dict[str, Decimal]:
    """Sum lines and add an explicit round_off so grand_total lands on a rupee."""
    subtotal_taxable = sum((l["taxable_value"] for l in lines), Decimal("0.00"))
    total_cgst = sum((l["cgst"] for l in lines), Decimal("0.00"))
    total_sgst = sum((l["sgst"] for l in lines), Decimal("0.00"))
    raw_total = sum((l["line_total"] for l in lines), Decimal("0.00"))
    grand_total = raw_total.quantize(_RUPEE, rounding=ROUND_HALF_UP)
    round_off = grand_total - raw_total
    return {
        "subtotal_taxable": subtotal_taxable,
        "total_cgst": total_cgst,
        "total_sgst": total_sgst,
        "raw_total": raw_total,
        "round_off": round_off,
        "grand_total": grand_total,
    }


async def _fetch_open_draft(conn, shop_id: str, draft_id: str):
    cur = await conn.execute(
        "SELECT * FROM draft_bills WHERE id = ? AND shop_id = ?", (draft_id, shop_id)
    )
    draft = await cur.fetchone()
    if draft is None:
        raise DraftNotFoundError(f"No draft bill with id '{draft_id}'.")
    if draft["status"] != "open":
        raise DraftNotFoundError(
            f"Draft '{draft_id}' is already {draft['status']} and cannot be changed.",
            {"status": draft["status"]},
        )
    return draft


async def _fetch_draft_items(conn, draft_id: str):
    cur = await conn.execute(
        """SELECT di.id AS item_id, di.qty, p.*
           FROM draft_bill_items di JOIN products p ON p.id = di.product_id
           WHERE di.draft_bill_id = ? ORDER BY di.rowid""",
        (draft_id,),
    )
    return await cur.fetchall()


def _draft_preview(draft, item_rows) -> dict[str, Any]:
    lines, warnings = [], []
    computed = []
    for r in item_rows:
        qty, mrp, rate = D(r["qty"]), D(r["mrp"]), D(r["gst_rate"])
        calc = compute_line_item(qty, mrp, rate)
        computed.append(calc)
        available = D(r["qty_on_hand"])
        if qty > available:
            warnings.append(
                f"'{r['name']}': requested {qty} but only {available} in stock — "
                "finalize will be refused unless fixed."
            )
        lines.append({
            "product_id": r["id"],
            "name": r["name"],
            "qty": float(qty),
            "unit": r["unit"],
            "mrp": float(mrp),
            "gst_rate": float(rate),
            "line_total": float(calc["line_total"]),
            "taxable_value": float(calc["taxable_value"]),
            "cgst": float(calc["cgst"]),
            "sgst": float(calc["sgst"]),
            "available_qty": float(available),
        })
    totals = compute_bill_totals(computed) if computed else None
    preview: dict[str, Any] = {
        "draft_id": draft["id"],
        "status": draft["status"],
        "customer_name": draft["customer_name"],
        "payment_mode": draft["payment_mode"],
        "payment_ref": draft["payment_ref"],
        "items": lines,
    }
    if totals:
        preview["totals"] = {k: float(v) for k, v in totals.items()}
    if warnings:
        preview["stock_warnings"] = warnings
    return preview


async def start_draft_bill(
    db_path: str, shop_id: str, chat_id: int, customer_name: str | None = None
) -> dict[str, Any]:
    """Open a new draft bill (cart). If this chat already has an open draft,
    return it instead of creating a duplicate (resumed_existing=True)."""
    async with open_db(db_path) as conn:
        async with immediate(conn):
            cur = await conn.execute(
                """SELECT * FROM draft_bills
                   WHERE shop_id = ? AND chat_id = ? AND status = 'open'
                   ORDER BY created_at DESC LIMIT 1""",
                (shop_id, chat_id),
            )
            existing = await cur.fetchone()
            if existing:
                items = await _fetch_draft_items(conn, existing["id"])
                preview = _draft_preview(existing, items)
                preview["resumed_existing"] = True
                return preview
            draft_id = new_id()
            await conn.execute(
                """INSERT INTO draft_bills (id, shop_id, chat_id, customer_name, status, created_at)
                   VALUES (?,?,?,?, 'open', ?)""",
                (draft_id, shop_id, chat_id, customer_name, utc_now_iso()),
            )
    return {
        "draft_id": draft_id,
        "status": "open",
        "customer_name": customer_name,
        "payment_mode": None,
        "items": [],
        "resumed_existing": False,
    }


async def add_item_to_draft(
    db_path: str, shop_id: str, draft_id: str, product_ref: str, qty: float
) -> dict[str, Any]:
    """Add (or merge into) a line. Resolves the product first — raises
    AmbiguousProductError / UnknownProductError rather than guessing (§6.1)."""
    quantity = D(qty)
    if quantity <= 0:
        raise ValidationError("Quantity must be > 0.")
    product = await resolve_product_strict(db_path, shop_id, product_ref)
    # Fail early on below-cost so the owner hears about it before finalize.
    _assert_not_below_cost(product)
    async with open_db(db_path) as conn:
        async with immediate(conn):
            draft = await _fetch_open_draft(conn, shop_id, draft_id)
            cur = await conn.execute(
                "SELECT id, qty FROM draft_bill_items WHERE draft_bill_id = ? AND product_id = ?",
                (draft_id, product["id"]),
            )
            line = await cur.fetchone()
            if line:
                await conn.execute(
                    "UPDATE draft_bill_items SET qty = ? WHERE id = ?",
                    (str(D(line["qty"]) + quantity), line["id"]),
                )
            else:
                await conn.execute(
                    "INSERT INTO draft_bill_items (id, draft_bill_id, product_id, qty) VALUES (?,?,?,?)",
                    (new_id(), draft_id, product["id"], str(quantity)),
                )
            items = await _fetch_draft_items(conn, draft_id)
            return _draft_preview(draft, items)


async def edit_item_in_draft(
    db_path: str, shop_id: str, draft_id: str, product_ref: str, new_qty: float
) -> dict[str, Any]:
    """Set a line's quantity (0 removes it)."""
    quantity = D(new_qty)
    if quantity < 0:
        raise ValidationError("Quantity cannot be negative.")
    product = await resolve_product_strict(db_path, shop_id, product_ref)
    async with open_db(db_path) as conn:
        async with immediate(conn):
            draft = await _fetch_open_draft(conn, shop_id, draft_id)
            cur = await conn.execute(
                "SELECT id FROM draft_bill_items WHERE draft_bill_id = ? AND product_id = ?",
                (draft_id, product["id"]),
            )
            line = await cur.fetchone()
            if line is None:
                raise ValidationError(
                    f"'{product['name']}' is not on draft '{draft_id}'.",
                    {"product_name": product["name"]},
                )
            if quantity == 0:
                await conn.execute("DELETE FROM draft_bill_items WHERE id = ?", (line["id"],))
            else:
                await conn.execute(
                    "UPDATE draft_bill_items SET qty = ? WHERE id = ?",
                    (str(quantity), line["id"]),
                )
            items = await _fetch_draft_items(conn, draft_id)
            return _draft_preview(draft, items)


async def remove_item_from_draft(
    db_path: str, shop_id: str, draft_id: str, product_ref: str
) -> dict[str, Any]:
    return await edit_item_in_draft(db_path, shop_id, draft_id, product_ref, 0)


async def view_draft_bill(db_path: str, shop_id: str, draft_id: str) -> dict[str, Any]:
    """Running subtotal + tax preview + stock warnings for an open draft."""
    async with open_db(db_path) as conn:
        draft = await _fetch_open_draft(conn, shop_id, draft_id)
        items = await _fetch_draft_items(conn, draft_id)
        return _draft_preview(draft, items)


async def get_open_draft_bill(db_path: str, shop_id: str, chat_id: int) -> dict[str, Any]:
    """The chat's current open draft, if any (survives restarts and /new)."""
    async with open_db(db_path) as conn:
        cur = await conn.execute(
            """SELECT * FROM draft_bills WHERE shop_id = ? AND chat_id = ? AND status = 'open'
               ORDER BY created_at DESC LIMIT 1""",
            (shop_id, chat_id),
        )
        draft = await cur.fetchone()
        if draft is None:
            return {"open_draft": None}
        items = await _fetch_draft_items(conn, draft["id"])
        return {"open_draft": _draft_preview(draft, items)}


async def set_payment_mode(
    db_path: str, shop_id: str, draft_id: str, mode: str, ref: str | None = None
) -> dict[str, Any]:
    mode = (mode or "").strip().lower()
    if mode not in PAYMENT_MODES:
        raise ValidationError(f"Payment mode must be one of {PAYMENT_MODES}, got '{mode}'.")
    async with open_db(db_path) as conn:
        async with immediate(conn):
            draft = await _fetch_open_draft(conn, shop_id, draft_id)
            await conn.execute(
                "UPDATE draft_bills SET payment_mode = ?, payment_ref = ? WHERE id = ?",
                (mode, ref, draft_id),
            )
            items = await _fetch_draft_items(conn, draft_id)
            cur = await conn.execute("SELECT * FROM draft_bills WHERE id = ?", (draft_id,))
            draft = await cur.fetchone()
            return _draft_preview(draft, items)


async def cancel_draft_bill(db_path: str, shop_id: str, draft_id: str) -> dict[str, Any]:
    """Abandon a draft. Stock was never touched, so this costs nothing (§6.4)."""
    async with open_db(db_path) as conn:
        async with immediate(conn):
            await _fetch_open_draft(conn, shop_id, draft_id)
            await conn.execute(
                "UPDATE draft_bills SET status = 'cancelled' WHERE id = ?", (draft_id,)
            )
    return {"draft_id": draft_id, "status": "cancelled"}


def _assert_not_below_cost(product: dict[str, Any]) -> None:
    mrp, rate, cost = D(product["mrp"]), D(product["gst_rate"]), D(product["cost_price"])
    ex_gst_unit = mrp / (Decimal(1) + rate / Decimal(100))
    if ex_gst_unit < cost:
        raise BelowCostError(
            f"Refusing to sell '{product['name']}' below cost: ex-GST price "
            f"{q2(ex_gst_unit)} < cost {cost}. Raise the MRP or correct the cost first.",
            {
                "product_name": product["name"],
                "ex_gst_selling_price": float(q2(ex_gst_unit)),
                "cost_price": float(cost),
            },
        )


async def finalize_bill(
    db_path: str,
    shop_id: str,
    draft_id: str,
    idempotency_key: str,
    payment_mode: str | None = None,
    payment_ref: str | None = None,
) -> dict[str, Any]:
    """The ONLY place stock is decremented. Single BEGIN IMMEDIATE transaction:

    1. Take the write lock up front (never read-then-lock — that's the race).
    2. Replay check: if idempotency_key already recorded, return the cached
       result with no side effects.
    3. Re-read every line's current qty_on_hand; if ANY line is short, roll
       back and raise OversellError listing every shortfall at once.
    4. Compute GST lines/totals (Decimal), invoice_no = MAX+1 for the shop,
       decrement stock + append stock_movements, write bills/bill_items,
       mark the draft finalized, record the idempotency key + result.
    """
    if not idempotency_key:
        raise ValidationError("finalize_bill requires an idempotency_key.")
    async with open_db(db_path) as conn:
        async with immediate(conn):
            cur = await conn.execute(
                "SELECT result_json FROM idempotency_keys WHERE key = ?", (idempotency_key,)
            )
            cached = await cur.fetchone()
            if cached:
                result = json.loads(cached["result_json"])
                result["idempotent_replay"] = True
                return result

            draft = await _fetch_open_draft(conn, shop_id, draft_id)
            mode = (payment_mode or draft["payment_mode"] or "").strip().lower()
            if not mode:
                raise MissingPaymentModeError(
                    "No payment mode on this draft. Ask the owner (cash/upi/card/khata) "
                    "or apply the shop's default_payment_mode preference."
                )
            if mode not in PAYMENT_MODES:
                raise ValidationError(f"Payment mode must be one of {PAYMENT_MODES}.")
            pay_ref = payment_ref if payment_ref is not None else draft["payment_ref"]

            khata_customer_id = None
            if mode == "khata":
                customer_name = (draft["customer_name"] or "").strip()
                if not customer_name:
                    raise ValidationError(
                        "A khata sale needs a customer name on the draft — ask whose khata."
                    )
                cur = await conn.execute(
                    "SELECT id FROM khata_customers WHERE shop_id = ? AND name = ? COLLATE NOCASE",
                    (shop_id, customer_name),
                )
                kc = await cur.fetchone()
                if kc is None:
                    raise UnknownKhataCustomerError(
                        f"'{customer_name}' has no khata account. Offer to create one "
                        "with create_khata_customer, then finalize again.",
                        {"customer_name": customer_name},
                    )
                khata_customer_id = kc["id"]

            items = await _fetch_draft_items(conn, draft_id)
            if not items:
                raise EmptyDraftError("This draft has no items — nothing to finalize.")

            # §6.2 step 2-3: re-read CURRENT stock inside the lock; collect every shortfall.
            shortfalls = []
            for r in items:
                requested, available = D(r["qty"]), D(r["qty_on_hand"])
                if requested > available:
                    shortfalls.append({
                        "product_name": r["name"],
                        "requested": float(requested),
                        "available": float(available),
                        "short_by": float(requested - available),
                    })
            if shortfalls:
                raise OversellError(
                    "Cannot finalize — not enough stock for "
                    + ", ".join(
                        f"{s['product_name']} (want {s['requested']}, have {s['available']})"
                        for s in shortfalls
                    ),
                    {"shortfalls": shortfalls},
                )

            for r in items:
                _assert_not_below_cost({
                    "name": r["name"], "mrp": r["mrp"],
                    "gst_rate": r["gst_rate"], "cost_price": r["cost_price"],
                })

            computed = [
                compute_line_item(D(r["qty"]), D(r["mrp"]), D(r["gst_rate"])) for r in items
            ]
            totals = compute_bill_totals(computed)

            cur = await conn.execute(
                "SELECT COALESCE(MAX(invoice_no), 0) + 1 AS next FROM bills WHERE shop_id = ?",
                (shop_id,),
            )
            invoice_no = (await cur.fetchone())["next"]

            bill_id = new_id()
            now = utc_now_iso()
            await conn.execute(
                """INSERT INTO bills
                   (id, shop_id, invoice_no, draft_bill_id, customer_name, subtotal_taxable,
                    total_cgst, total_sgst, round_off, grand_total, payment_mode, payment_ref,
                    created_at)
                   VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                (bill_id, shop_id, invoice_no, draft_id, draft["customer_name"],
                 str(totals["subtotal_taxable"]), str(totals["total_cgst"]),
                 str(totals["total_sgst"]), str(totals["round_off"]),
                 str(totals["grand_total"]), mode, pay_ref, now),
            )

            line_dicts = []
            for r, calc in zip(items, computed):
                await conn.execute(
                    """INSERT INTO bill_items
                       (id, bill_id, product_name, hsn_code, qty, unit, mrp, taxable_value,
                        gst_rate, cgst_amount, sgst_amount, line_total)
                       VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (new_id(), bill_id, r["name"], r["hsn_code"], str(D(r["qty"])),
                     r["unit"], str(D(r["mrp"])), str(calc["taxable_value"]),
                     str(D(r["gst_rate"])), str(calc["cgst"]), str(calc["sgst"]),
                     str(calc["line_total"])),
                )
                await conn.execute(
                    """INSERT INTO stock_movements (id, product_id, delta, reason, ref_id, created_at)
                       VALUES (?,?,?,?,?,?)""",
                    (new_id(), r["id"], str(-D(r["qty"])), "bill_finalize", bill_id, now),
                )
                await conn.execute(
                    "UPDATE products SET qty_on_hand = qty_on_hand - ? WHERE id = ?",
                    (str(D(r["qty"])), r["id"]),
                )
                line_dicts.append({
                    "name": r["name"], "hsn_code": r["hsn_code"], "qty": float(D(r["qty"])),
                    "unit": r["unit"], "mrp": float(D(r["mrp"])),
                    "taxable_value": float(calc["taxable_value"]),
                    "gst_rate": float(D(r["gst_rate"])), "cgst": float(calc["cgst"]),
                    "sgst": float(calc["sgst"]), "line_total": float(calc["line_total"]),
                })

            await conn.execute(
                "UPDATE draft_bills SET status = 'finalized', finalized_at = ?, "
                "payment_mode = ?, payment_ref = ? WHERE id = ?",
                (now, mode, pay_ref, draft_id),
            )

            if mode == "khata":
                await conn.execute(
                    """INSERT INTO khata_ledger (id, customer_id, amount, note, ref_bill_id, created_at)
                       VALUES (?,?,?,?,?,?)""",
                    (new_id(), khata_customer_id, str(totals["grand_total"]),
                     f"Bill #{invoice_no} on khata", bill_id, now),
                )

            result = {
                "bill_id": bill_id,
                "invoice_no": invoice_no,
                "customer_name": draft["customer_name"] or "Walk-in",
                "payment_mode": mode,
                "payment_ref": pay_ref,
                "created_at": now,
                "items": line_dicts,
                "subtotal_taxable": float(totals["subtotal_taxable"]),
                "total_cgst": float(totals["total_cgst"]),
                "total_sgst": float(totals["total_sgst"]),
                "round_off": float(totals["round_off"]),
                "grand_total": float(totals["grand_total"]),
                "charged_to_khata": mode == "khata",
            }
            # §6.5: key + result recorded in the SAME transaction as the bill.
            await conn.execute(
                "INSERT INTO idempotency_keys (key, result_json, created_at) VALUES (?,?,?)",
                (idempotency_key, json.dumps(result), now),
            )
            return result


async def get_bill(db_path: str, shop_id: str, bill_ref: str) -> dict[str, Any]:
    """Fetch a finalized bill by id or invoice number ('latest' for most recent)."""
    async with open_db(db_path) as conn:
        row = None
        if bill_ref == "latest":
            cur = await conn.execute(
                "SELECT * FROM bills WHERE shop_id = ? ORDER BY invoice_no DESC LIMIT 1",
                (shop_id,),
            )
            row = await cur.fetchone()
        else:
            cur = await conn.execute(
                "SELECT * FROM bills WHERE shop_id = ? AND id = ?", (shop_id, bill_ref)
            )
            row = await cur.fetchone()
            if row is None and str(bill_ref).isdigit():
                cur = await conn.execute(
                    "SELECT * FROM bills WHERE shop_id = ? AND invoice_no = ?",
                    (shop_id, int(bill_ref)),
                )
                row = await cur.fetchone()
        if row is None:
            raise ValidationError(f"No bill found for '{bill_ref}'.")
        cur = await conn.execute(
            "SELECT * FROM bill_items WHERE bill_id = ? ORDER BY rowid", (row["id"],)
        )
        items = await cur.fetchall()
    return {
        "bill_id": row["id"],
        "invoice_no": row["invoice_no"],
        "customer_name": row["customer_name"] or "Walk-in",
        "payment_mode": row["payment_mode"],
        "payment_ref": row["payment_ref"],
        "created_at": row["created_at"],
        "subtotal_taxable": float(row["subtotal_taxable"]),
        "total_cgst": float(row["total_cgst"]),
        "total_sgst": float(row["total_sgst"]),
        "round_off": float(row["round_off"]),
        "grand_total": float(row["grand_total"]),
        "items": [
            {
                "name": i["product_name"], "hsn_code": i["hsn_code"], "qty": float(i["qty"]),
                "unit": i["unit"], "mrp": float(i["mrp"]),
                "taxable_value": float(i["taxable_value"]), "gst_rate": float(i["gst_rate"]),
                "cgst": float(i["cgst_amount"]), "sgst": float(i["sgst_amount"]),
                "line_total": float(i["line_total"]),
            }
            for i in items
        ],
    }
