"""Khata (credit ledger) skill. Append-only ledger; balance is always SUM(amount).

Guardrails (§6.7): charging/settling a customer who doesn't exist raises
UnknownKhataCustomerError (the agent offers to create them — never guesses),
and a payment larger than the outstanding balance raises OverpaymentError
unless the owner explicitly confirmed (allow_overpayment=True).
"""

from __future__ import annotations

import os
from datetime import datetime, timezone
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

from app.agent.errors import OverpaymentError, UnknownKhataCustomerError, ValidationError
from app.agent.skills.inventory import D
from app.db.connection import immediate, new_id, open_db, utc_now_iso


async def _get_customer(conn, shop_id: str, name: str):
    cur = await conn.execute(
        "SELECT * FROM khata_customers WHERE shop_id = ? AND name = ? COLLATE NOCASE",
        (shop_id, (name or "").strip()),
    )
    return await cur.fetchone()


async def _balance(conn, customer_id: str) -> Decimal:
    cur = await conn.execute(
        "SELECT COALESCE(SUM(amount), 0) AS bal FROM khata_ledger WHERE customer_id = ?",
        (customer_id,),
    )
    return D((await cur.fetchone())["bal"])


async def create_khata_customer(db_path: str, shop_id: str, name: str) -> dict[str, Any]:
    """Open a khata account. Only call after the owner confirms the name."""
    name = (name or "").strip()
    if not name:
        raise ValidationError("Customer name is required.")
    async with open_db(db_path) as conn:
        async with immediate(conn):
            existing = await _get_customer(conn, shop_id, name)
            if existing:
                bal = await _balance(conn, existing["id"])
                return {"created": False, "customer": {"id": existing["id"], "name": existing["name"]},
                        "balance": float(bal)}
            customer_id = new_id()
            await conn.execute(
                "INSERT INTO khata_customers (id, shop_id, name) VALUES (?,?,?)",
                (customer_id, shop_id, name),
            )
    return {"created": True, "customer": {"id": customer_id, "name": name}, "balance": 0.0}


async def charge_to_khata(
    db_path: str,
    shop_id: str,
    customer_name: str,
    amount: float,
    note: str | None = None,
    ref_bill_id: str | None = None,
) -> dict[str, Any]:
    """Add a credit charge (+amount) to a customer's khata."""
    value = D(amount)
    if value <= 0:
        raise ValidationError("Charge amount must be > 0.")
    async with open_db(db_path) as conn:
        async with immediate(conn):
            customer = await _get_customer(conn, shop_id, customer_name)
            if customer is None:
                raise UnknownKhataCustomerError(
                    f"'{customer_name}' has no khata account. Offer to create one with "
                    "create_khata_customer instead of guessing.",
                    {"customer_name": customer_name},
                )
            await conn.execute(
                """INSERT INTO khata_ledger (id, customer_id, amount, note, ref_bill_id, created_at)
                   VALUES (?,?,?,?,?,?)""",
                (new_id(), customer["id"], str(value), note, ref_bill_id, utc_now_iso()),
            )
            balance = await _balance(conn, customer["id"])
    return {
        "customer_name": customer["name"],
        "charged": float(value),
        "note": note,
        "ref_bill_id": ref_bill_id,
        "balance": float(balance),
    }


async def record_khata_payment(
    db_path: str,
    shop_id: str,
    customer_name: str,
    amount: float,
    allow_overpayment: bool = False,
) -> dict[str, Any]:
    """Record a payment (-amount). If the payment exceeds the outstanding
    balance, refuses with OverpaymentError so the agent confirms with the
    owner first (retry with allow_overpayment=True to store an advance)."""
    value = D(amount)
    if value <= 0:
        raise ValidationError("Payment amount must be > 0.")
    async with open_db(db_path) as conn:
        async with immediate(conn):
            customer = await _get_customer(conn, shop_id, customer_name)
            if customer is None:
                raise UnknownKhataCustomerError(
                    f"'{customer_name}' has no khata account — nothing to settle. "
                    "Offer to create the account if this is a new customer.",
                    {"customer_name": customer_name},
                )
            balance = await _balance(conn, customer["id"])
            if value > balance and not allow_overpayment:
                raise OverpaymentError(
                    f"Payment {value} exceeds {customer['name']}'s outstanding balance "
                    f"{balance}. Confirm with the owner before recording an advance "
                    "(retry with allow_overpayment=true).",
                    {"balance": float(balance), "payment": float(value),
                     "customer_name": customer["name"]},
                )
            await conn.execute(
                """INSERT INTO khata_ledger (id, customer_id, amount, note, ref_bill_id, created_at)
                   VALUES (?,?,?,?,?,?)""",
                (new_id(), customer["id"], str(-value), "payment received", None, utc_now_iso()),
            )
            balance = await _balance(conn, customer["id"])
    return {"customer_name": customer["name"], "paid": float(value), "balance": float(balance)}


async def get_khata_balance(db_path: str, shop_id: str, customer_name: str) -> dict[str, Any]:
    """Outstanding balance + recent ledger entries for one customer."""
    async with open_db(db_path) as conn:
        customer = await _get_customer(conn, shop_id, customer_name)
        if customer is None:
            raise UnknownKhataCustomerError(
                f"'{customer_name}' has no khata account.",
                {"customer_name": customer_name},
            )
        balance = await _balance(conn, customer["id"])
        cur = await conn.execute(
            """SELECT amount, note, ref_bill_id, created_at FROM khata_ledger
               WHERE customer_id = ? ORDER BY created_at DESC, rowid DESC LIMIT 10""",
            (customer["id"],),
        )
        entries = await cur.fetchall()
    return {
        "customer_name": customer["name"],
        "balance": float(balance),
        "recent_entries": [
            {"amount": float(e["amount"]), "note": e["note"],
             "ref_bill_id": e["ref_bill_id"], "at": e["created_at"]}
            for e in entries
        ],
    }


async def list_khata_customers_with_balance(db_path: str, shop_id: str) -> dict[str, Any]:
    """All khata customers with balances, biggest debtors first."""
    async with open_db(db_path) as conn:
        cur = await conn.execute(
            """SELECT c.name, COALESCE(SUM(l.amount), 0) AS balance
               FROM khata_customers c LEFT JOIN khata_ledger l ON l.customer_id = c.id
               WHERE c.shop_id = ?
               GROUP BY c.id ORDER BY balance DESC""",
            (shop_id,),
        )
        rows = await cur.fetchall()
    customers = [{"name": r["name"], "balance": float(r["balance"])} for r in rows]
    return {
        "customers": customers,
        "total_outstanding": float(sum(D(c["balance"]) for c in customers if c["balance"] > 0)),
    }


def _tz() -> ZoneInfo:
    return ZoneInfo(os.environ.get("SAUDAGAR_TZ", "Asia/Kolkata"))


async def get_khata_aging(db_path: str, shop_id: str, min_days: int = 0) -> dict[str, Any]:
    """Outstanding credit aged by how long each customer's oldest unsettled
    charge has stood (read-only). 'age' is days since the earliest charge that
    the running payments haven't yet covered (FIFO settlement). Buckets:
    0-15 / 16-30 / 31+ days. Only customers with a positive balance and age
    >= min_days are returned, oldest first — the basis for reminders."""
    now = datetime.now(_tz())
    async with open_db(db_path) as conn:
        cur = await conn.execute(
            """SELECT c.id, c.name FROM khata_customers c WHERE c.shop_id = ?""",
            (shop_id,),
        )
        customers = await cur.fetchall()
        out = []
        for c in customers:
            cur = await conn.execute(
                """SELECT amount, created_at FROM khata_ledger
                   WHERE customer_id = ? ORDER BY created_at ASC, rowid ASC""",
                (c["id"],),
            )
            entries = await cur.fetchall()
            balance = sum((D(e["amount"]) for e in entries), Decimal("0"))
            if balance <= 0:
                continue
            # FIFO: payments (negative) settle the oldest charges first; the
            # oldest still-unsettled charge sets the age.
            payment_pool = sum((-D(e["amount"]) for e in entries if D(e["amount"]) < 0),
                               Decimal("0"))
            oldest_unsettled = None
            for e in entries:
                amt = D(e["amount"])
                if amt <= 0:
                    continue
                if payment_pool >= amt:
                    payment_pool -= amt
                    continue
                oldest_unsettled = e["created_at"]
                break
            if oldest_unsettled is None:
                oldest_unsettled = entries[-1]["created_at"]
            age = (now - datetime.fromisoformat(oldest_unsettled).astimezone(_tz())).days
            if age < min_days:
                continue
            bucket = "0-15" if age <= 15 else ("16-30" if age <= 30 else "31+")
            out.append({"customer_name": c["name"], "balance": float(balance),
                        "oldest_unsettled_days": age, "bucket": bucket})
    out.sort(key=lambda x: -x["oldest_unsettled_days"])
    totals = {"0-15": 0.0, "16-30": 0.0, "31+": 0.0}
    for x in out:
        totals[x["bucket"]] += x["balance"]
    return {
        "as_of": now.date().isoformat(),
        "min_days": min_days,
        "customers": out,
        "bucket_totals": {k: round(v, 2) for k, v in totals.items()},
        "total_outstanding": round(sum(x["balance"] for x in out), 2),
    }
