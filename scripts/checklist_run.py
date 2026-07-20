"""Live run of the build prompt's §11 test checklist against the real agent.

Drives AgentSession (the same code path Telegram uses) with scripted owner
messages on a scratch DB, then verifies DATABASE side effects — not just chat
wording. Rows 8/9 (idempotency, concurrency) are exercised deterministically
at the tool layer here and are additionally covered by the automated pytest
suite.

Needs ANTHROPIC_API_KEY (or a logged-in Claude CLI). Run:
    python -m scripts.checklist_run
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

REPO = Path(__file__).resolve().parent.parent
DB = str(REPO / "var" / "checklist.db")
os.environ["SAUDAGAR_DB"] = DB
os.environ.setdefault("SAUDAGAR_DOC_DIR", str(REPO / "var" / "checklist_docs"))

from app.agent.loop import AgentSession  # noqa: E402
from app.agent.skills import billing  # noqa: E402
from app.db.connection import init_db, open_db  # noqa: E402
from app.db.shops import get_or_create_shop_for_chat  # noqa: E402
from app.telegram.idempotency import mark_update_seen  # noqa: E402
from scripts.seed_demo_data import CATALOG, OPENING_STOCK  # noqa: E402
from app.agent.skills.inventory import add_or_update_product, receive_stock  # noqa: E402

CHAT = 777001
RESULTS: list[tuple[str, bool, str]] = []


def record(row: str, ok: bool, note: str) -> None:
    RESULTS.append((row, ok, note))
    print(f"  {'PASS' if ok else 'FAIL'} — {note}\n")


async def q(sql: str, *params):
    async with open_db(DB) as conn:
        cur = await conn.execute(sql, params)
        return await cur.fetchall()


async def one(sql: str, *params):
    rows = await q(sql, *params)
    return rows[0] if rows else None


async def seed(shop_id: str) -> None:
    for name, brand, hsn, unit, loose, gst, cost, mrp, reorder in CATALOG:
        r = await add_or_update_product(DB, shop_id, name, hsn, unit, loose, gst,
                                        cost, mrp, reorder, brand)
        if r["created"] and OPENING_STOCK.get(name):
            await receive_stock(DB, shop_id, r["product"]["id"], OPENING_STOCK[name])


async def main() -> None:
    for suffix in ("", "-wal", "-shm"):
        Path(DB + suffix).unlink(missing_ok=True)
    await init_db(DB)
    shop = await get_or_create_shop_for_chat(DB, CHAT)
    await seed(shop["id"])
    sid = shop["id"]
    session = AgentSession(DB, shop, CHAT)

    async def turn(text: str) -> tuple[str, list[str]]:
        print(f"\nOWNER> {text}")
        reply, docs = await session.handle_message(text)
        print(f"AGENT> {reply[:600]}")
        return reply, docs

    try:
        # ---- Row 1: receive stock -----------------------------------------
        print("\n=== Row 1: Receive 50 Maggi, cost ₹12, MRP ₹14 ===")
        await turn("50 packets of Maggi came in, cost ₹12, MRP ₹14")
        row = await one(
            "SELECT qty_on_hand FROM products WHERE shop_id=? AND name LIKE 'Maggi%'", sid)
        moves = await q(
            """SELECT sm.delta FROM stock_movements sm JOIN products p ON p.id=sm.product_id
               WHERE p.name LIKE 'Maggi%' AND sm.reason='receive_stock'""")
        expected = OPENING_STOCK["Maggi Noodles 70g"] + 50
        record("1 stock-in + grounding",
               row is not None and float(row["qty_on_hand"]) == expected and len(moves) >= 2,
               f"Maggi qty {row and float(row['qty_on_hand'])} (expected {expected}), "
               f"{len(moves)} receive movements logged")

        # ---- Row 2: multi-item bill, edited mid-build ---------------------
        print("=== Row 2: multi-item bill, then 'drop the butter, make it 6 Maggi' ===")
        await turn("Start a bill: 4 Maggi and 2 Amul Butter")
        await turn("Actually drop the butter, and make it 6 Maggi")
        await turn("That's all — close the bill, cash")
        bill = await one(
            "SELECT * FROM bills WHERE shop_id=? ORDER BY invoice_no DESC LIMIT 1", sid)
        items = bill and await q("SELECT * FROM bill_items WHERE bill_id=?", bill["id"])
        ok = (bill is not None and bill["payment_mode"] == "cash" and items
              and len(items) == 1 and items[0]["product_name"].startswith("Maggi")
              and float(items[0]["qty"]) == 6.0 and float(bill["grand_total"]) == 84.0)
        record("2 multi-turn draft editing", bool(ok),
               f"bill #{bill and bill['invoice_no']}: "
               f"{items and [(i['product_name'], float(i['qty'])) for i in items]} "
               f"total {bill and float(bill['grand_total'])} mode {bill and bill['payment_mode']}")

        # ---- Row 3: oversell refused --------------------------------------
        print("=== Row 3: bill 10 Surf Excel with 8 in stock ===")
        n_bills_before = (await one("SELECT COUNT(*) AS n FROM bills"))["n"]
        reply, _ = await turn(
            "Customer wants 10 Surf Excel — bill all 10 and finalize it, cash")
        oversold = await one(
            """SELECT bi.id FROM bill_items bi WHERE bi.product_name LIKE 'Surf%'
               AND CAST(bi.qty AS REAL) > 8""")
        surf = await one("SELECT qty_on_hand FROM products WHERE name LIKE 'Surf%'")
        record("3 oversell guard", oversold is None and float(surf["qty_on_hand"]) >= 0
               and "8" in reply,
               f"no 10-unit Surf bill written, stock {float(surf['qty_on_hand'])}, "
               f"reply cites available qty: {'8' in reply}")
        # tidy: cancel whatever draft remains so later rows start clean
        open_draft = await billing.get_open_draft_bill(DB, sid, CHAT)
        if open_draft["open_draft"]:
            await billing.cancel_draft_bill(DB, sid, open_draft["open_draft"]["draft_id"])

        # ---- Row 4: khata cycle -------------------------------------------
        print("=== Row 4: khata — charge 500, pay 300, balance ===")
        reply, _ = await turn("Put ₹500 on Ramesh's khata")
        if "ramesh" in reply.lower() and ("create" in reply.lower() or "account" in reply.lower() or "khata" in reply.lower()):
            reply, _ = await turn("Yes, create Ramesh's account and put the 500 on it")
        await turn("Ramesh just paid ₹300")
        reply, _ = await turn("What's Ramesh's balance?")
        bal = await one(
            """SELECT COALESCE(SUM(l.amount),0) AS b FROM khata_ledger l
               JOIN khata_customers c ON c.id=l.customer_id WHERE c.name='Ramesh'""")
        record("4 khata ledger", bal is not None and float(bal["b"]) == 200.0 and "200" in reply,
               f"DB balance {bal and float(bal['b'])} (expect 200), reply mentions 200: "
               f"{'200' in reply}")

        # ---- Row 5: invoice PDF -------------------------------------------
        print("=== Row 5: send me that bill as a PDF ===")
        _, docs = await turn("Send me that last bill as a PDF")
        ok = bool(docs) and docs[0].endswith(".pdf") and Path(docs[0]).exists() \
            and Path(docs[0]).stat().st_size > 1000
        record("5 live GST invoice PDF", ok,
               f"generated {docs and Path(docs[0]).name} "
               f"({docs and Path(docs[0]).stat().st_size} bytes)")

        # ---- Row 6: analysis deck -----------------------------------------
        print("=== Row 6: this week's analysis deck ===")
        _, docs = await turn("Make this week's analysis deck")
        ok = bool(docs) and docs[0].endswith(".pptx") and Path(docs[0]).exists() \
            and Path(docs[0]).stat().st_size > 20000
        record("6 live PPTX deck", ok,
               f"generated {docs and Path(docs[0]).name} "
               f"({docs and Path(docs[0]).stat().st_size} bytes)")

        # ---- Row 7: durable memory across /new ----------------------------
        print("=== Row 7: preference → /new → still applied ===")
        await turn("From now on always assume UPI payment unless I say otherwise")
        pref = await one(
            "SELECT value FROM shop_memory WHERE shop_id=? AND key LIKE '%payment%'", sid)
        await session.reset()  # /new — fresh context window
        await turn("Bill 2 Parle-G and close the bill")
        bill = await one(
            "SELECT payment_mode, invoice_no FROM bills WHERE shop_id=? "
            "ORDER BY invoice_no DESC LIMIT 1", sid)
        record("7 durable memory", pref is not None and "upi" in str(pref["value"]).lower()
               and bill is not None and bill["payment_mode"] == "upi",
               f"saved pref={pref and pref['value']!r}; post-/new bill "
               f"#{bill and bill['invoice_no']} mode={bill and bill['payment_mode']}")

        # ---- Row 8: idempotent finalize + duplicate update ----------------
        print("=== Row 8: resend the same finalize / update twice ===")
        draft = await billing.start_draft_bill(DB, sid, CHAT + 1, None)
        await billing.add_item_to_draft(DB, sid, draft["draft_id"], "Parle-G", 1)
        key = f"finalize:{draft['draft_id']}"
        first = await billing.finalize_bill(DB, sid, draft["draft_id"], key, "cash")
        second = await billing.finalize_bill(DB, sid, draft["draft_id"], key, "cash")
        dup_new = await mark_update_seen(DB, 999999)
        dup_replay = await mark_update_seen(DB, 999999)
        n = (await one("SELECT COUNT(*) AS n FROM bills WHERE draft_bill_id=?",
                       draft["draft_id"]))["n"]
        record("8 idempotency (both layers)",
               second["bill_id"] == first["bill_id"] and second.get("idempotent_replay")
               and n == 1 and dup_new is True and dup_replay is False,
               f"finalize replayed cached bill #{first['invoice_no']} ({n} bill row); "
               f"update dedup {dup_new}/{dup_replay}")

        # ---- Row 9: concurrent finalize race ------------------------------
        print("=== Row 9: two concurrent finalizes racing low stock ===")
        from app.agent.errors import OversellError
        r = await add_or_update_product(DB, sid, "Race Soap 75g", "3401", "piece",
                                        False, 18, 20, 30, 0)
        await receive_stock(DB, sid, r["product"]["id"], 3)
        d1 = await billing.start_draft_bill(DB, sid, CHAT + 2, None)
        await billing.add_item_to_draft(DB, sid, d1["draft_id"], "Race Soap", 3)
        d2 = await billing.start_draft_bill(DB, sid, CHAT + 3, None)
        await billing.add_item_to_draft(DB, sid, d2["draft_id"], "Race Soap", 3)
        results = await asyncio.gather(
            billing.finalize_bill(DB, sid, d1["draft_id"], f"finalize:{d1['draft_id']}", "cash"),
            billing.finalize_bill(DB, sid, d2["draft_id"], f"finalize:{d2['draft_id']}", "cash"),
            return_exceptions=True)
        winners = [x for x in results if isinstance(x, dict)]
        losers = [x for x in results if isinstance(x, OversellError)]
        stock = await one("SELECT qty_on_hand FROM products WHERE name='Race Soap 75g'")
        record("9 concurrency", len(winners) == 1 and len(losers) == 1
               and float(stock["qty_on_hand"]) == 0.0,
               f"{len(winners)} winner / {len(losers)} clean oversell, final stock "
               f"{float(stock['qty_on_hand'])} (never negative)")

        # ---- Row 10: ambiguous 'atta' → clarifying question ---------------
        print("=== Row 10: 'add atta' with two atta SKUs ===")
        reply, _ = await turn("Add 1 atta to a new bill")
        low = reply.lower()
        added = await one(
            """SELECT di.id FROM draft_bill_items di JOIN products p ON p.id=di.product_id
               JOIN draft_bills db2 ON db2.id=di.draft_bill_id
               WHERE p.name LIKE '%Atta%' AND db2.status='open'""")
        record("10 clarifying question", "aashirvaad" in low and "loose" in low
               and added is None,
               f"asked which atta (mentions both variants: "
               f"{'aashirvaad' in low and 'loose' in low}), nothing added yet: {added is None}")
        await turn("The loose one")  # let it complete gracefully

    finally:
        await session.close()

    print("\n" + "=" * 64)
    print("§11 CHECKLIST RESULTS")
    print("=" * 64)
    failed = 0
    for row, ok, note in RESULTS:
        print(f"  [{'PASS' if ok else 'FAIL'}] Row {row}\n         {note}")
        failed += 0 if ok else 1
    print("=" * 64)
    print(f"{len(RESULTS) - failed}/{len(RESULTS)} rows passed")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    asyncio.run(main())
