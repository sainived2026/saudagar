"""The agent control loop: Claude Agent SDK wiring (§5).

The SDK provides the observe → reason → act → feed-result-back → continue loop
natively; this module supplies (a) the typed tool surface as an in-process MCP
server scoped to one shop/chat, and (b) per-chat sessions that hydrate durable
shop memory into the system prompt at session start (§8).

No intent router lives here or anywhere else: the model decides which tools to
call and in what order. Business rules are enforced inside the tools.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable
from zoneinfo import ZoneInfo

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    ResultMessage,
    TextBlock,
    create_sdk_mcp_server,
    tool,
)

from app.agent.errors import SaudagarError
from app.agent.skills import analytics, billing, documents, inventory, khata, memory
from app.db.connection import _REPO_ROOT

log = logging.getLogger("saudagar.agent")

_SYSTEM_PROMPT_PATH = Path(__file__).resolve().parent / "system_prompt.md"
DEFAULT_MODEL = "claude-opus-4-8"


@dataclass
class ToolContext:
    """Everything a tool needs that the model must NOT control."""

    db_path: str
    shop: dict[str, Any]
    chat_id: int
    # File paths produced this turn (PDF/PPTX) — drained by the Telegram layer.
    pending_documents: list[str] = field(default_factory=list)

    @property
    def shop_id(self) -> str:
        return self.shop["id"]


def _obj_schema(properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {"type": "object", "properties": properties, "required": required}


_S = {"type": "string"}
_N = {"type": "number"}
_B = {"type": "boolean"}


def build_saudagar_tools(ctx: ToolContext) -> list[Any]:
    """All typed tools, closed over the shop/chat context.

    Docstring style note: descriptions are written for the model — when to
    call, what comes back, what to do with refusals.
    """
    tools: list[Any] = []

    def register(name: str, description: str, schema: dict[str, Any]):
        def deco(fn: Callable[[dict[str, Any]], Awaitable[Any]]):
            async def handler(args: dict[str, Any]) -> dict[str, Any]:
                started = time.monotonic()
                try:
                    data = await fn(args)
                    log.info("tool=%s shop=%s ok in %.0fms args=%s",
                             name, ctx.shop_id, 1000 * (time.monotonic() - started),
                             json.dumps(args, ensure_ascii=False, default=str)[:300])
                    return {"content": [{"type": "text",
                                         "text": json.dumps(data, ensure_ascii=False, default=str)}]}
                except SaudagarError as exc:
                    log.info("tool=%s shop=%s refused: %s", name, ctx.shop_id, exc.message)
                    return {"content": [{"type": "text",
                                         "text": json.dumps(exc.to_dict(), ensure_ascii=False)}],
                            "is_error": True}
                except Exception:
                    log.exception("tool=%s shop=%s crashed", name, ctx.shop_id)
                    return {"content": [{"type": "text", "text": json.dumps({
                        "error": "InternalError",
                        "message": "Unexpected internal error — tell the owner something "
                                   "went wrong on our side and to try again.",
                    })}], "is_error": True}

            tools.append(tool(name, description, schema)(handler))
            return fn

        return deco

    db, shop_id, chat_id = ctx.db_path, ctx.shop_id, ctx.chat_id

    # ------------------------------------------------------------- inventory
    @register(
        "resolve_product",
        "Match the owner's words ('atta', '2 packets of maggi') against the catalog. "
        "Returns status resolved (one product), ambiguous (candidates — ask the owner "
        "which one, never pick yourself), or not_found (offer to add the product). "
        "Call this before acting whenever you're not certain which SKU is meant.",
        _obj_schema({"free_text": _S}, ["free_text"]),
    )
    async def _resolve(args):
        return await inventory.resolve_product(db, shop_id, args["free_text"])

    @register(
        "add_or_update_product",
        "Create a catalog product, or update prices/attributes of an existing one "
        "(matched by exact name). unit is one of kg/g/l/ml/packet/dozen/piece; "
        "is_loose marks weigh-and-sell goods; gst_rate is the slab percent (0/5/12/18); "
        "cost_price is what the shop paid EX-GST; mrp is the GST-INCLUSIVE selling "
        "price per unit. Refuses (BelowCostError) if the ex-GST selling price would "
        "be under cost. Gather all fields from the owner before calling.",
        _obj_schema({
            "name": _S, "hsn_code": _S, "unit": _S, "is_loose": _B,
            "gst_rate": _N, "cost_price": _N, "mrp": _N,
            "reorder_level": _N, "brand": _S,
        }, ["name", "hsn_code", "unit", "is_loose", "gst_rate", "cost_price", "mrp"]),
    )
    async def _add_product(args):
        return await inventory.add_or_update_product(
            db, shop_id, args["name"], args["hsn_code"], args["unit"],
            args["is_loose"], args["gst_rate"], args["cost_price"], args["mrp"],
            args.get("reorder_level", 0), args.get("brand"),
        )

    @register(
        "receive_stock",
        "Record goods arriving: '50 packets of Maggi came in, cost 12' → qty 50, "
        "cost_price 12. Appends an auditable stock movement and bumps qty_on_hand. "
        "Pass cost_price only when the owner states a (new) purchase cost.",
        _obj_schema({"product_ref": _S, "qty": _N, "cost_price": _N},
                    ["product_ref", "qty"]),
    )
    async def _receive(args):
        return await inventory.receive_stock(
            db, shop_id, args["product_ref"], args["qty"], args.get("cost_price")
        )

    @register(
        "get_stock_level",
        "Current stock for one product ('how much sugar do we have'). Raises an "
        "ambiguous error with candidates if the reference matches several SKUs.",
        _obj_schema({"product_ref": _S}, ["product_ref"]),
    )
    async def _stock(args):
        return await inventory.get_stock_level(db, shop_id, args["product_ref"])

    @register(
        "list_catalog",
        "The complete product catalog — every SKU with unit, GST slab, MRP, and "
        "current stock. Use for 'what products do we have' / 'show the catalog' "
        "and to ground yourself before suggesting items.",
        _obj_schema({}, []),
    )
    async def _catalog(args):
        return await inventory.list_catalog(db, shop_id)

    @register(
        "list_low_stock",
        "Everything at or below its reorder level — for 'what's running low' and "
        "reorder planning.",
        _obj_schema({}, []),
    )
    async def _low(args):
        return await inventory.list_low_stock(db, shop_id)

    @register(
        "adjust_stock",
        "Auditable stock correction for spoilage/breakage/count fixes (delta may be "
        "negative). A reason note is mandatory. There is deliberately no way to "
        "delete stock history — corrections are new movements.",
        _obj_schema({"product_ref": _S, "delta": _N, "note": _S},
                    ["product_ref", "delta", "note"]),
    )
    async def _adjust(args):
        return await inventory.adjust_stock(db, shop_id, args["product_ref"],
                                            args["delta"], args["note"])

    # --------------------------------------------------------------- billing
    @register(
        "start_draft_bill",
        "Open a draft bill (cart) for this chat. If an open draft already exists it "
        "is returned instead (resumed_existing=true) — one cart at a time. Set "
        "customer_name when the owner names the customer (needed for khata sales).",
        _obj_schema({"customer_name": _S}, []),
    )
    async def _start(args):
        return await billing.start_draft_bill(db, shop_id, chat_id, args.get("customer_name"))

    @register(
        "add_item_to_draft",
        "Add qty of a product to the draft (same product merges into one line). "
        "Resolves the reference first: ambiguous → ask the owner which SKU; unknown "
        "→ offer to add the product. The preview it returns includes stock warnings "
        "— relay them so the owner isn't surprised at finalize.",
        _obj_schema({"draft_id": _S, "product_ref": _S, "qty": _N},
                    ["draft_id", "product_ref", "qty"]),
    )
    async def _add_item(args):
        return await billing.add_item_to_draft(db, shop_id, args["draft_id"],
                                               args["product_ref"], args["qty"])

    @register(
        "edit_item_in_draft",
        "Set a line's quantity ('make it 6 Maggi' → new_qty 6). new_qty 0 removes "
        "the line. Returns the updated preview.",
        _obj_schema({"draft_id": _S, "product_ref": _S, "new_qty": _N},
                    ["draft_id", "product_ref", "new_qty"]),
    )
    async def _edit_item(args):
        return await billing.edit_item_in_draft(db, shop_id, args["draft_id"],
                                                args["product_ref"], args["new_qty"])

    @register(
        "remove_item_from_draft",
        "Drop a line from the draft entirely ('drop the butter').",
        _obj_schema({"draft_id": _S, "product_ref": _S}, ["draft_id", "product_ref"]),
    )
    async def _remove_item(args):
        return await billing.remove_item_from_draft(db, shop_id, args["draft_id"],
                                                    args["product_ref"])

    @register(
        "view_draft_bill",
        "The draft's current lines, running subtotal, tax preview, and stock "
        "warnings. Use it to show the owner where the bill stands.",
        _obj_schema({"draft_id": _S}, ["draft_id"]),
    )
    async def _view(args):
        return await billing.view_draft_bill(db, shop_id, args["draft_id"])

    @register(
        "get_open_draft_bill",
        "This chat's currently open draft, if any. Call when you're unsure whether "
        "a cart is pending (e.g. after /new or a restart).",
        _obj_schema({}, []),
    )
    async def _open_draft(args):
        return await billing.get_open_draft_bill(db, shop_id, chat_id)

    @register(
        "set_payment_mode",
        "Record how the bill will be paid: cash, upi, card, or khata (credit — "
        "requires a customer_name on the draft and an existing khata account). "
        "Apply the shop's default_payment_mode preference when the owner doesn't say.",
        _obj_schema({"draft_id": _S, "mode": _S, "ref": _S}, ["draft_id", "mode"]),
    )
    async def _set_mode(args):
        return await billing.set_payment_mode(db, shop_id, args["draft_id"],
                                              args["mode"], args.get("ref"))

    @register(
        "finalize_bill",
        "Close the draft: the ONLY action that decrements stock and writes the "
        "immutable bill (sequential invoice number, GST split, round-off). Safe to "
        "retry — a repeat call returns the same bill without double-billing. "
        "Refuses with a full shortfall list if ANY line exceeds current stock "
        "(relay every short item in one message), and refuses below-cost lines. "
        "payment_mode here overrides/sets the draft's mode; mode 'khata' also "
        "charges the customer's khata in the same transaction.",
        _obj_schema({"draft_id": _S, "payment_mode": _S, "payment_ref": _S},
                    ["draft_id"]),
    )
    async def _finalize(args):
        # §6.5: the loop, not the model, supplies the idempotency key —
        # one key per finalize intent (per draft).
        return await billing.finalize_bill(
            db, shop_id, args["draft_id"],
            idempotency_key=f"finalize:{args['draft_id']}",
            payment_mode=args.get("payment_mode"),
            payment_ref=args.get("payment_ref"),
        )

    @register(
        "cancel_draft_bill",
        "Abandon the draft. Nothing was committed, so stock is untouched.",
        _obj_schema({"draft_id": _S}, ["draft_id"]),
    )
    async def _cancel(args):
        return await billing.cancel_draft_bill(db, shop_id, args["draft_id"])

    @register(
        "get_bill",
        "Fetch a finalized bill with full line detail. bill_ref: 'latest', an "
        "invoice number, or a bill id.",
        _obj_schema({"bill_ref": _S}, ["bill_ref"]),
    )
    async def _get_bill(args):
        return await billing.get_bill(db, shop_id, args["bill_ref"])

    # ----------------------------------------------------------------- khata
    @register(
        "create_khata_customer",
        "Open a khata (credit) account. Only call AFTER the owner confirms the "
        "exact name — typically when a charge was refused because the customer "
        "doesn't exist yet.",
        _obj_schema({"name": _S}, ["name"]),
    )
    async def _create_customer(args):
        return await khata.create_khata_customer(db, shop_id, args["name"])

    @register(
        "charge_to_khata",
        "Put an amount on a customer's credit ('Ramesh will pay later'). Refuses "
        "for unknown customers — offer to create the account, never guess. Use "
        "ref_bill_id when the charge corresponds to a finalized bill (note that "
        "finalize_bill with payment_mode 'khata' already does this for you).",
        _obj_schema({"customer_name": _S, "amount": _N, "note": _S, "ref_bill_id": _S},
                    ["customer_name", "amount"]),
    )
    async def _charge(args):
        return await khata.charge_to_khata(db, shop_id, args["customer_name"],
                                           args["amount"], args.get("note"),
                                           args.get("ref_bill_id"))

    @register(
        "record_khata_payment",
        "Record money received against a khata. If the payment exceeds the "
        "outstanding balance the tool refuses — confirm with the owner that they "
        "really want to hold an advance, then retry with allow_overpayment=true.",
        _obj_schema({"customer_name": _S, "amount": _N, "allow_overpayment": _B},
                    ["customer_name", "amount"]),
    )
    async def _pay(args):
        return await khata.record_khata_payment(db, shop_id, args["customer_name"],
                                                args["amount"],
                                                args.get("allow_overpayment", False))

    @register(
        "get_khata_balance",
        "One customer's outstanding balance plus their recent ledger entries.",
        _obj_schema({"customer_name": _S}, ["customer_name"]),
    )
    async def _balance(args):
        return await khata.get_khata_balance(db, shop_id, args["customer_name"])

    @register(
        "list_khata_customers_with_balance",
        "All khata customers with balances, biggest debtors first — for reminders "
        "and the analysis deck.",
        _obj_schema({}, []),
    )
    async def _customers(args):
        return await khata.list_khata_customers_with_balance(db, shop_id)

    # ------------------------------------------------------------- analytics
    @register(
        "get_daily_close",
        "End-of-day numbers for one date (default today): total sales, tax "
        "collected, cash/UPI/card/khata split, top items. Use for 'how did we do "
        "today / close the day'.",
        _obj_schema({"date": _S}, []),
    )
    async def _close(args):
        return await analytics.get_daily_close(db, shop_id, args.get("date"))

    @register(
        "get_sales_summary",
        "Aggregate stats for an inclusive date range (YYYY-MM-DD): revenue, bill "
        "count, average bill value, payment split, top items by revenue AND units "
        "(with share percentages), per-day revenue. This is the raw material for "
        "deck insights.",
        _obj_schema({"start_date": _S, "end_date": _S}, ["start_date", "end_date"]),
    )
    async def _summary(args):
        return await analytics.get_sales_summary(db, shop_id, args["start_date"],
                                                 args["end_date"])

    @register(
        "get_gst_collected",
        "CGST/SGST collected in a date range, broken down by GST slab.",
        _obj_schema({"start_date": _S, "end_date": _S}, ["start_date", "end_date"]),
    )
    async def _gst(args):
        return await analytics.get_gst_collected(db, shop_id, args["start_date"],
                                                 args["end_date"])

    @register(
        "get_reorder_recommendations",
        "Predict what to reorder from recent sales velocity (read-only). For "
        "'what should I restock' / 'what's running out soon'. Returns, per "
        "at-risk SKU: daily sell-rate, days of stock left, a suggested order "
        "quantity and its cost. days_ahead is the horizon (default 7).",
        _obj_schema({"days_ahead": {"type": "integer"}}, []),
    )
    async def _reorder(args):
        return await analytics.get_reorder_recommendations(
            db, shop_id, int(args.get("days_ahead", 7))
        )

    @register(
        "get_khata_aging",
        "Age the outstanding credit — how long each customer's oldest "
        "unsettled charge has stood (FIFO), bucketed 0-15 / 16-30 / 31+ days. "
        "For 'who owes me the longest' and to decide who to remind. Set "
        "min_days to only show balances older than N days.",
        _obj_schema({"min_days": {"type": "integer"}}, []),
    )
    async def _aging(args):
        return await khata.get_khata_aging(db, shop_id, int(args.get("min_days", 0)))

    # ------------------------------------------------------------- documents
    @register(
        "generate_invoice_pdf",
        "Render a finalized bill as a GST invoice PDF. bill_ref: 'latest', an "
        "invoice number, or a bill id. The PDF is sent to the chat automatically "
        "after your reply — just confirm it's on the way; never print file paths.",
        _obj_schema({"bill_ref": _S}, ["bill_ref"]),
    )
    async def _invoice(args):
        result = await documents.generate_invoice_pdf(db, shop_id, args["bill_ref"])
        ctx.pending_documents.append(result["file_path"])
        return {k: v for k, v in result.items() if k != "file_path"} | {"attached": True}

    @register(
        "generate_analysis_deck",
        "Build the 8-slide PPTX analysis deck for a date range from live data. "
        "REQUIRED workflow: first call get_sales_summary, get_gst_collected, "
        "list_low_stock and list_khata_customers_with_balance, study the numbers, "
        "then pass 3-5 insight bullets you derived from those exact figures "
        "(cite the numbers, e.g. 'Maggi drove 22% of units but 9% of revenue'). "
        "The deck is sent to the chat automatically after your reply.",
        _obj_schema({
            "start_date": _S, "end_date": _S,
            "insights": {"type": "array", "items": _S},
        }, ["start_date", "end_date", "insights"]),
    )
    async def _deck(args):
        result = await documents.generate_analysis_deck(
            db, shop_id, args["start_date"], args["end_date"], args["insights"]
        )
        ctx.pending_documents.append(result["file_path"])
        return {k: v for k, v in result.items() if k != "file_path"} | {"attached": True}

    # ---------------------------------------------------------------- memory
    @register(
        "get_shop_preference",
        "Read one saved standing preference by key (e.g. default_payment_mode). "
        "All preferences are already injected at session start; use this only to "
        "re-check or when a key wasn't in the injected list.",
        _obj_schema({"key": _S}, ["key"]),
    )
    async def _get_pref(args):
        return await memory.get_shop_preference(db, shop_id, args["key"])

    @register(
        "set_shop_preference",
        "Save a standing preference the moment the owner states one ('always "
        "assume UPI' → key default_payment_mode, value upi; 'default atta is "
        "Aashirvaad 5kg' → key default_atta_variant). Snake_case keys. These "
        "survive new chats and restarts — this is the shop's durable memory.",
        _obj_schema({"key": _S, "value": _S}, ["key", "value"]),
    )
    async def _set_pref(args):
        return await memory.set_shop_preference(db, shop_id, args["key"], args["value"])

    return tools


async def render_system_prompt(db_path: str, shop: dict[str, Any]) -> str:
    """Base prompt + live session context: shop identity, today's date, and the
    durable preferences hydrated from shop_memory (§8)."""
    base = _SYSTEM_PROMPT_PATH.read_text(encoding="utf-8")
    prefs = await memory.get_all_preferences(db_path, shop["id"])
    tz = ZoneInfo(os.environ.get("SAUDAGAR_TZ", "Asia/Kolkata"))
    today = datetime.now(tz)
    prefs_block = (
        "\n".join(f"- {k}: {v}" for k, v in prefs.items())
        if prefs else "(none saved yet)"
    )
    return (
        f"{base}\n\n"
        f"## Session context (live)\n\n"
        f"- Shop: {shop['name']} — GSTIN {shop.get('gstin') or 'n/a'} — "
        f"{shop.get('address') or ''}\n"
        f"- Today: {today.strftime('%A, %d %B %Y')} ({today.date().isoformat()}, "
        f"{tz.key})\n"
        f"- Standing preferences (apply automatically, don't re-ask):\n{prefs_block}\n"
    )


class AgentSession:
    """One conversation with the shop owner: a ClaudeSDKClient plus the tool
    server scoped to their shop/chat. /new discards it; durable state lives in
    SQLite, so a fresh session still knows the shop's preferences."""

    def __init__(self, db_path: str, shop: dict[str, Any], chat_id: int):
        self.db_path = db_path
        self.shop = shop
        self.chat_id = chat_id
        self.ctx = ToolContext(db_path=db_path, shop=shop, chat_id=chat_id)
        self._client: ClaudeSDKClient | None = None
        self._lock = asyncio.Lock()

    async def _ensure_client(self) -> ClaudeSDKClient:
        if self._client is not None:
            return self._client
        server = create_sdk_mcp_server(
            name="saudagar", version="1.0.0", tools=build_saudagar_tools(self.ctx)
        )
        workdir = _REPO_ROOT / "var" / "agent_workdir"
        workdir.mkdir(parents=True, exist_ok=True)
        options = ClaudeAgentOptions(
            system_prompt=await render_system_prompt(self.db_path, self.shop),
            mcp_servers={"saudagar": server},
            allowed_tools=["mcp__saudagar__*"],
            tools=[],  # no built-in tools — the shop tools are the whole surface
            permission_mode="bypassPermissions",
            setting_sources=[],
            model=os.environ.get("SAUDAGAR_MODEL") or DEFAULT_MODEL,
            max_turns=40,
            cwd=str(workdir),
        )
        client = ClaudeSDKClient(options=options)
        await client.connect()
        self._client = client
        log.info("session started chat=%s shop=%s", self.chat_id, self.shop["id"])
        return client

    async def handle_message(self, text: str) -> tuple[str, list[str]]:
        """Run one owner message through the agent loop. Returns (reply text,
        document file paths generated this turn)."""
        async with self._lock:
            client = await self._ensure_client()
            self.ctx.pending_documents.clear()
            await client.query(text)
            assistant_texts: list[str] = []
            result_text: str | None = None
            async for message in client.receive_response():
                if isinstance(message, AssistantMessage):
                    turn_text = "".join(
                        b.text for b in message.content if isinstance(b, TextBlock)
                    ).strip()
                    if turn_text:
                        assistant_texts.append(turn_text)
                elif isinstance(message, ResultMessage):
                    if getattr(message, "result", None):
                        result_text = str(message.result)
            reply = (result_text or (assistant_texts[-1] if assistant_texts else "")).strip()
            if not reply:
                reply = "Ho gaya."  # tool-only turn with no text; acknowledge
            docs = list(self.ctx.pending_documents)
            self.ctx.pending_documents.clear()
            return reply, docs

    async def reset(self) -> None:
        """/new — throw away the conversation. Durable memory survives in SQLite."""
        async with self._lock:
            if self._client is not None:
                try:
                    await self._client.disconnect()
                except Exception:
                    log.warning("disconnect on reset failed", exc_info=True)
                self._client = None

    async def close(self) -> None:
        await self.reset()
