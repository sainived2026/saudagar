# Saudagar — an agentic kirana-store manager on Telegram

*Saudagar (सौदागर) — "merchant." A conversational agent that runs a kirana
store's books — stock, GST billing, khata credit, analytics, invoices and
decks — entirely from a Telegram chat.*

**Live bot:** [@SaudagarKiranaBot](https://t.me/SaudagarKiranaBot) — deployed as
an always-on Railway worker (see Deployment).

---

## Harness: Claude Agent SDK (Python) — and why

The brief's core rule is **no intent router**: the model must decide which
tools to call, in what order, and when to ask a clarifying question. The
[Claude Agent SDK](https://code.claude.com/docs/en/agent-sdk) gives exactly
that shape natively — a built-in observe → reason → act → feed-result-back →
continue loop, in-process custom tools (`@tool` + `create_sdk_mcp_server`),
and per-conversation sessions (`ClaudeSDKClient`) that keep multi-turn context
like a half-built bill "in mind" while the durable truth stays in SQLite.
Python specifically because the artifact stack (`reportlab`, `python-pptx`)
and `python-telegram-bot` are the most mature options for this deliverable
set. There is no `if/elif` dispatcher anywhere in this repo — grep for
yourself; the only routing is Claude reading tool docstrings.

Rest of the stack, per the brief's recommendations: **python-telegram-bot
v21+** with long polling everywhere (no webhook TLS/URL registration to
babysit during a review window) · **SQLite via aiosqlite** in WAL mode with
`BEGIN IMMEDIATE` write transactions (real write locking without standing up
Postgres) · **reportlab** (pure-Python, no GTK runtime to chase) ·
**python-pptx with native chart objects** (editable charts, not pasted
images) · **Railway** worker for deployment.

## How the control loop works

```
Telegram update ─→ update_id dedup (transport idempotency)
                ─→ per-chat AgentSession (Claude Agent SDK client)
                     system prompt = base + shop identity + today's date
                                   + ALL durable preferences from shop_memory
                     model ⇄ 31 typed tools (in-process MCP server,
                             scoped to this shop; each tool = 1 DB transaction)
                ─→ reply sanitized to plain text + chunked to Telegram
                   (+ send_document for any PDF/PPTX produced this turn)
```

One owner message can chain many tool calls ("receive 50 Maggi and tell me
what's low" → `receive_stock`, `list_low_stock`, one combined reply). `/new`
throws away the conversation window; everything durable (stock, bills, khata,
preferences) lives in SQLite and survives.

## Skill / tool surface

Designing this surface is the graded exercise; the shape chosen: **thin,
typed tools that each own one transaction**, with docstrings written like
briefing a new hire (the model routes entirely off them).

| Skill | Tools | Notes |
|---|---|---|
| inventory | `resolve_product`, `add_or_update_product`, `receive_stock`, `get_stock_level`, `list_catalog`, `list_low_stock`, `adjust_stock` | `resolve_product` returns `ambiguous` + candidates — the agent asks, never guesses. `adjust_stock` exists because deleting stock rows is refused by design. |
| billing | `start_draft_bill`, `add_item_to_draft`, `edit_item_in_draft`, `remove_item_from_draft`, `view_draft_bill`, `get_open_draft_bill`, `set_payment_mode`, `finalize_bill`, `cancel_draft_bill`, `get_bill` | Draft = the multi-turn cart. `finalize_bill` is the only code path that touches stock. |
| khata | `create_khata_customer`, `charge_to_khata`, `record_khata_payment`, `get_khata_balance`, `list_khata_customers_with_balance` | Append-only ledger; balance is always `SUM(amount)`. |
| analytics | `get_daily_close`, `get_sales_summary`, `get_gst_collected`, `get_reorder_recommendations` | IST-aware date windows over immutable bill snapshots. `get_reorder_recommendations` is the sales-velocity stretch (below). |
| khata (reporting) | `get_khata_aging` | FIFO debt aging in 0-15 / 16-30 / 31+ buckets — the reminders stretch (below). |
| documents | `generate_invoice_pdf`, `generate_analysis_deck` | Always rendered from live DB data at request time. |
| memory | `get_shop_preference`, `set_shop_preference` | Durable, keyed by `shop_id` — never by conversation. |

Typed refusals (`OversellError`, `BelowCostError`, `AmbiguousProductError`,
`UnknownKhataCustomerError`, `OverpaymentError`, …) carry structured payloads;
the agent's job is to turn them into one helpful message.

## The nine hard parts — actual solutions

**Grounding.** Tool modules are the only code that reads `products`; the
system prompt forbids stating any price/stock/balance that didn't come from a
tool result *this turn*. Ambiguity is a first-class tool outcome, not a guess.

**Oversell guard.** `finalize_bill` opens `BEGIN IMMEDIATE` (write lock taken
*before* any read — read-then-lock is the race), re-reads every line's current
`qty_on_hand` inside the lock, and if anything is short raises `OversellError`
listing **every** short item (product, requested, available) so the owner
fixes the whole bill in one message. Nothing partial ever commits.

**GST correctness.** MRP is GST-inclusive. Per line, in `Decimal` with
`ROUND_HALF_UP`: `taxable = round(total / (1+r/100), 2)`; `tax = total −
taxable`; `cgst = round(tax/2, 2)`; `sgst = tax − cgst` — the remainder, so
`cgst + sgst == tax` *exactly* (never off by a paisa). 0%-slab items skip tax.
An explicit `round_off` line lands `grand_total` on the nearest rupee and is
printed on the invoice. Known-pair tests in `tests/test_gst_math.py`.

**Multi-turn bills.** `draft_bills`/`draft_bill_items` are the mutable
scratch pad; `bills`/`bill_items` are write-once snapshots (name, HSN, rate,
tax captured at sale time — never re-derived). Stock is untouched until
finalize commits; an abandoned draft costs nothing (tested).

**Idempotency.** Two layers, deliberately separate. *Transport:* every update
runs `INSERT OR IGNORE` into `seen_telegram_updates` before any work — a
redelivered update is a no-op. *Business:* the loop (not the model) injects
`idempotency_key = f"finalize:{draft_id}"` into every finalize; the key +
result JSON commit **in the same transaction** as the bill, so a crash
between "committed" and "replied" can't double-bill on retry — the retry gets
the cached bill back. A *failed* finalize records no key, so retry-after-
restock genuinely finalizes.

**Concurrency.** `BEGIN IMMEDIATE` under WAL serializes all writers at the
database layer, which also makes `invoice_no = MAX+1` safe with no separate
sequence machinery. `tests/test_concurrency.py` races two finalizes over
stock for one: exactly one wins, the loser gets a clean shortfall, stock ends
at 0 (never negative), and four parallel finalizes get invoice numbers
1,2,3,4 with no duplicates.

**Guardrails.** All in tools, all typed: below-cost compares the **ex-GST**
unit price (`mrp/(1+r/100)`) against ex-GST `cost_price` — comparing
inclusive MRP to cost would falsely flag normal sales (tested both ways;
amusingly, the guard caught the brief's own example — Maggi at MRP ₹14 /
cost ₹12 is genuinely below cost in the 18% slab, fine at 12%). Stock rows
can't be deleted — only auditable `adjust_stock` movements. Unknown khata
customers are refused with an offer to create; overpayments are refused until
the owner explicitly confirms an advance.

**Real artifacts.** `generate_invoice_pdf` renders the §9 layout with a
reusable Platypus table function from the immutable bill snapshot.
`generate_analysis_deck` builds all 8 slides from live aggregates with
*native* pptx charts (bar × 2, pie). The insights slide is forced honest: the
tool **rejects** calls without 3–5 insight bullets, and the system prompt
requires the agent to fetch the real numbers first and cite them — so the
insights are model-written from data, never template filler.

**Memory across sessions.** `shop_memory` is keyed by `shop_id` only. Session
start hydrates *all* preferences into the system prompt, so "always assume
UPI" applies in a brand-new `/new` chat without being repeated. Saving a
preference is the model recognizing standing-preference language and calling
`set_shop_preference` — no phrase matching anywhere.

## Stretch goals implemented (§7)

Two low-risk, read-only additions that reuse data the store already records:

- **Reorder from sales velocity** — `get_reorder_recommendations` computes each
  SKU's daily sell-rate from `stock_movements` over a trailing window and the
  days of stock left, flags anything running out within the horizon (or below
  reorder level), and suggests an order quantity + cost. "What should I
  restock?" now gets a data-backed answer.
- **Khata debt aging + reminders** — `get_khata_aging` ages each customer's
  outstanding balance by their oldest *unsettled* charge (FIFO — payments clear
  the oldest charges first), bucketed 0-15 / 16-30 / 31+ days. The agent turns
  that into polite reminder messages on request.

Deliberately **not** attempted: FEFO/expiry tracking, voice orders, barcode —
these need new schema or new I/O surfaces, and the brief warns a shaky stretch
on top of the core is worse than none. The core nine hard parts and eight
deliverables came first.

## Design calls the brief left open

- **`payment_mode: "khata"` on finalize** charges the customer's ledger in
  the same transaction as the bill (atomic credit sale), while standalone
  `charge_to_khata` still exists for ad-hoc credit. Two-step "finalize then
  charge" risks the agent forgetting step two.
- **One open draft per chat** — `start_draft_bill` resumes an existing open
  cart instead of creating siblings; `get_open_draft_bill` lets a fresh
  session rediscover it after `/new` or a restart.
- **The loop, not the model, mints idempotency keys** — one key per finalize
  *intent* (per draft), so a model retry can't accidentally mint a new key
  and double-bill.
- **Clarifying question style** (row 10): name all candidates concretely in
  one short question — "Aashirvaad Atta 5kg or loose atta?" — rather than a
  generic "which one?".
- **Confirmation policy:** act directly on clear requests; confirm only
  ambiguity, surprising side effects (overpayment → advance), and khata
  account creation. No "are you sure?" per line item — the chat is the product.

## Run locally

```bash
python -m venv .venv && .venv/Scripts/activate    # or source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env                              # add TELEGRAM_BOT_TOKEN + ANTHROPIC_API_KEY
python -m app.main                                # long-polls Telegram
python -m scripts.seed_demo_data                  # optional demo catalog (after first /start)
```

Node.js 18+ must be on PATH (the Agent SDK ships the Claude Code CLI as its
runtime). Tests: `python -m pytest -q` (62 tests, no API key needed).
Full live checklist (§11) against the real agent: `python -m scripts.checklist_run`
— last run: **10/10 rows passed** (transcript verifiable by re-running).

## Deployment

Railway worker (Dockerfile-based, always-on, no exposed port):

```bash
railway init && railway volume add --mount-path /srv/saudagar/var
railway variables set TELEGRAM_BOT_TOKEN=... ANTHROPIC_API_KEY=...
railway up
```

The volume keeps `saudagar.db` across redeploys. `Procfile` included for
Render/Heroku-style worker dynos as an alternative.

## Known limitations

- Single shop per deployment in practice (schema is multi-tenant-ready via
  `shop_id` everywhere; the Telegram chat↔shop mapping already exists).
- Intra-state GST only (CGST/SGST). IGST would need a place-of-supply field.
- Voice notes, images, and barcode input are out of scope; text only.
- SQLite is the right size for one shop; multi-shop scale would move to
  Postgres (`SELECT … FOR UPDATE` replacing the whole-file write lock).
- Rupee glyph on the PDF is written as "Rs." (core PDF fonts lack ₹); a
  bundled Unicode TTF is a cosmetic follow-up.
- Conversation context is in-process; a bot restart starts a fresh session
  (durable books + preferences are unaffected, and the open cart is
  rediscoverable via `get_open_draft_bill`). Idle sessions are evicted after
  an hour (configurable) so a long-lived deployment doesn't accumulate agent
  subprocesses.
