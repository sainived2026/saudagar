# TASK: Build "Saudagar" — an agentic kirana-store manager on Telegram
### (BigMantra's "Supermarket Ops Agent" take-home brief — project codename: Saudagar)

You are a senior full-stack + agentic-AI engineer. Build a **real, working,
deployable** system, not a prototype. This is being graded on whether the
agent genuinely reasons over messy requests and keeps a store's books
consistent — not on whether it demos well once.

## 0. The one rule that overrides everything else

**No intent router.** If you catch yourself writing an `if/elif` chain or a
regex dispatcher that maps phrases like `"how much sugar"` → `check_stock()`,
stop — you've taken the wrong turn and it is an automatic fail per the brief.
The **model** decides which tool(s) to call, in what order, and asks
clarifying questions itself. Your job is to design a rich, well-typed tool
surface and a system prompt that lets the model reason — not to pre-decide
the logic tree for it. All *business rules* (GST math, oversell guard,
idempotency, khata rules) live inside the tools, enforced at the data layer —
never trust the model to "remember" a business rule; make it structurally
unable to violate one.

## 1. Tech stack (pick this unless you have a strong justified reason not to)

| Concern | Choice | Why |
|---|---|---|
| Agent harness | **Claude Agent SDK** (Python) | Matches the brief's first-listed option; gives you a native control loop + tool-use loop + subagent/skill file conventions out of the box |
| Language | Python 3.11+ | Best library support for the doc-gen requirements below |
| Bot transport | `python-telegram-bot` v21+ (async), **long polling everywhere** (dev and prod) | Simple, well-documented, gives you `update.update_id` for idempotency; skips webhook TLS/URL-registration setup entirely — one less moving part for a review-window deployment on Railway/Render/Fly |
| Database | **SQLite** via `aiosqlite`, WAL mode on | Brief explicitly allows SQLite; WAL + `BEGIN IMMEDIATE` gives you real write-locking without standing up Postgres |
| PDF invoices | `reportlab` (Platypus tables, programmatic layout) | Pure-Python, zero native dependencies — installs cleanly on Windows dev machines, Docker, and every PaaS with no GTK/Pango runtime to chase down. (`weasyprint` renders nicer from HTML/CSS but needs the GTK3 native runtime installed *outside* pip — a real risk of silently breaking PDF generation right before your demo. Only switch to it if you've already verified the runtime installs cleanly in your actual deploy target.) |
| PPTX deck | `python-pptx` with **native chart objects** (`chart_data` / `XL_CHART_TYPE`), not pasted matplotlib images | Native charts are editable and look like a real analyst built the deck — a stronger signal than baked-in images |
| Deployment | Railway, Render, or Fly.io (small always-on worker/polling process) | Needs to stay live "while we review" — pick whichever you can stand up fastest with a Procfile/worker dyno |

State this choice and your reasoning in the README (§13 below) regardless —
don't just silently follow this table.

## 2. Repository structure

```
saudagar/
├── README.md
├── .env.example
├── pyproject.toml / requirements.txt
├── app/
│   ├── main.py                 # bot entrypoint, wires Telegram -> agent loop
│   ├── agent/
│   │   ├── system_prompt.md    # the agent's own instructions (see §6)
│   │   ├── skills/             # one skill module per domain (see §5)
│   │   │   ├── inventory.py
│   │   │   ├── billing.py
│   │   │   ├── khata.py
│   │   │   ├── analytics.py
│   │   │   ├── documents.py
│   │   │   └── memory.py
│   │   └── loop.py              # observe->reason->act->feed-back->continue
│   ├── db/
│   │   ├── schema.sql           # DDL, see §4
│   │   ├── migrations/
│   │   └── connection.py        # WAL setup, transaction helpers
│   ├── telegram/
│   │   ├── handlers.py
│   │   └── idempotency.py       # update_id dedup, see §7.5
│   └── documents/
│       ├── invoice_pdf.py       # reportlab Platypus layout, see §9
│       └── deck_builder.py
├── tests/
│   ├── test_gst_math.py
│   ├── test_oversell_guard.py
│   ├── test_idempotency.py
│   ├── test_concurrency.py
│   └── test_khata.py
└── scripts/
    └── seed_demo_data.py
```

## 3. Data model — implement this schema (adapt types, keep the constraints)

```sql
-- Every table has a shop_id so this could support multiple shops later,
-- even though this assignment runs one shop = one Telegram chat.
CREATE TABLE shops (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  gstin TEXT,
  address TEXT,
  telegram_chat_id INTEGER UNIQUE NOT NULL
);

CREATE TABLE products (
  id TEXT PRIMARY KEY,
  shop_id TEXT NOT NULL REFERENCES shops(id),
  name TEXT NOT NULL,               -- "Aashirvaad Atta 5kg", "Sugar (loose)"
  brand TEXT,
  hsn_code TEXT NOT NULL,
  unit TEXT NOT NULL CHECK (unit IN ('kg','g','l','ml','packet','dozen','piece')),
  is_loose BOOLEAN NOT NULL DEFAULT 0,
  gst_rate NUMERIC NOT NULL,        -- 0, 5, 12, 18 ...
  cost_price NUMERIC NOT NULL,      -- what the shop paid, ex-GST
  mrp NUMERIC NOT NULL,             -- GST-INCLUSIVE sell price, per unit
  qty_on_hand NUMERIC NOT NULL DEFAULT 0,
  reorder_level NUMERIC NOT NULL DEFAULT 0,
  UNIQUE(shop_id, name)
);

CREATE TABLE stock_movements (       -- append-only audit trail, never mutate qty_on_hand directly outside a tool
  id TEXT PRIMARY KEY,
  product_id TEXT NOT NULL REFERENCES products(id),
  delta NUMERIC NOT NULL,            -- +ve = receipt, -ve = sale/adjustment
  reason TEXT NOT NULL,              -- 'receive_stock' | 'bill_finalize' | 'adjustment'
  ref_id TEXT,                       -- bill id or receipt id
  created_at TEXT NOT NULL
);

CREATE TABLE draft_bills (            -- the in-progress cart; only this is mutable pre-finalize
  id TEXT PRIMARY KEY,
  shop_id TEXT NOT NULL REFERENCES shops(id),
  chat_id INTEGER NOT NULL,
  customer_name TEXT,                -- nullable = walk-in
  payment_mode TEXT,                 -- 'cash'|'upi'|'card', can be set late
  payment_ref TEXT,
  status TEXT NOT NULL DEFAULT 'open' CHECK (status IN ('open','finalized','cancelled')),
  created_at TEXT NOT NULL,
  finalized_at TEXT
);

CREATE TABLE draft_bill_items (
  id TEXT PRIMARY KEY,
  draft_bill_id TEXT NOT NULL REFERENCES draft_bills(id),
  product_id TEXT NOT NULL REFERENCES products(id),
  qty NUMERIC NOT NULL
);

CREATE TABLE bills (                  -- immutable once written; created only by finalize_bill
  id TEXT PRIMARY KEY,
  shop_id TEXT NOT NULL REFERENCES shops(id),
  invoice_no INTEGER NOT NULL,        -- sequential per shop
  draft_bill_id TEXT REFERENCES draft_bills(id),
  customer_name TEXT,
  subtotal_taxable NUMERIC NOT NULL,
  total_cgst NUMERIC NOT NULL,
  total_sgst NUMERIC NOT NULL,
  round_off NUMERIC NOT NULL DEFAULT 0,
  grand_total NUMERIC NOT NULL,
  payment_mode TEXT NOT NULL,
  payment_ref TEXT,
  created_at TEXT NOT NULL,
  UNIQUE(shop_id, invoice_no)
);

CREATE TABLE bill_items (              -- snapshot values at sale time — never re-derive from products later
  id TEXT PRIMARY KEY,
  bill_id TEXT NOT NULL REFERENCES bills(id),
  product_name TEXT NOT NULL,
  hsn_code TEXT NOT NULL,
  qty NUMERIC NOT NULL,
  unit TEXT NOT NULL,
  mrp NUMERIC NOT NULL,
  taxable_value NUMERIC NOT NULL,
  gst_rate NUMERIC NOT NULL,
  cgst_amount NUMERIC NOT NULL,
  sgst_amount NUMERIC NOT NULL,
  line_total NUMERIC NOT NULL
);

CREATE TABLE khata_customers (
  id TEXT PRIMARY KEY,
  shop_id TEXT NOT NULL REFERENCES shops(id),
  name TEXT NOT NULL,
  UNIQUE(shop_id, name)
);

CREATE TABLE khata_ledger (            -- append-only, balance is always SUM(amount)
  id TEXT PRIMARY KEY,
  customer_id TEXT NOT NULL REFERENCES khata_customers(id),
  amount NUMERIC NOT NULL,             -- +ve = charged to credit, -ve = payment received
  note TEXT,
  ref_bill_id TEXT REFERENCES bills(id),
  created_at TEXT NOT NULL
);

CREATE TABLE shop_memory (             -- DURABLE, keyed by shop, NOT by conversation/thread
  shop_id TEXT NOT NULL REFERENCES shops(id),
  key TEXT NOT NULL,                   -- 'default_payment_mode' | 'default_atta_variant' | 'shop_display_name' | ...
  value TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY (shop_id, key)
);

CREATE TABLE idempotency_keys (        -- business-level idempotency (see §7.5)
  key TEXT PRIMARY KEY,
  result_json TEXT NOT NULL,
  created_at TEXT NOT NULL
);

CREATE TABLE seen_telegram_updates (   -- transport-level idempotency (see §7.5)
  update_id INTEGER PRIMARY KEY,
  processed_at TEXT NOT NULL
);
```

## 4. The skill / tool surface — design it, don't hardcode around it

You are explicitly NOT given a fixed tool list — the brief says designing
this surface *is* the exercise. Below is the **minimum set of capabilities**
each skill module must expose as typed tools with clear docstrings (the
model reads these docstrings to decide when to call them — write them like
you're briefing a new hire, not like code comments).

**`inventory.py`**
- `add_or_update_product(name, hsn_code, unit, is_loose, gst_rate, cost_price, mrp, reorder_level)`
- `receive_stock(product_ref, qty, cost_price=None)` → logs a `stock_movements` row, updates `qty_on_hand`
- `get_stock_level(product_ref)`
- `list_low_stock()` — anything at/below `reorder_level`
- `resolve_product(free_text)` — fuzzy-matches "atta" against multiple SKUs; if ambiguous, **return an "ambiguous" result with the candidates** so the agent can ask the owner which one — do not guess inside the tool

**`billing.py`** (the multi-turn cart lives here)
- `start_draft_bill(chat_id, customer_name=None)`
- `add_item_to_draft(draft_id, product_ref, qty)` — calls `resolve_product` internally; raises if unknown SKU (grounding — never invent a product)
- `edit_item_in_draft(draft_id, product_ref, new_qty)` / `remove_item_from_draft(...)`
- `view_draft_bill(draft_id)` — returns running subtotal + tax preview
- `set_payment_mode(draft_id, mode, ref=None)`
- `finalize_bill(draft_id, idempotency_key)` — **the only place stock is decremented.** See §7.2–7.5 for the exact transaction contract this must implement.
- `cancel_draft_bill(draft_id)`

**`khata.py`**
- `charge_to_khata(customer_name, amount, note=None, ref_bill_id=None)`
- `record_khata_payment(customer_name, amount)`
- `get_khata_balance(customer_name)`
- `list_khata_customers_with_balance()` — for reminders / stretch goal

**`analytics.py`**
- `get_daily_close(date=None)` → total sales, tax collected, cash/UPI/card split, top items
- `get_sales_summary(start_date, end_date)` — feeds the PPTX deck
- `get_gst_collected(start_date, end_date)` — CGST/SGST breakdown by slab

**`documents.py`**
- `generate_invoice_pdf(bill_id)` → returns a file path/bytes; see §9
- `generate_analysis_deck(start_date, end_date)` → PPTX; see §10

**`memory.py`**
- `get_shop_preference(key)` / `set_shop_preference(key, value)` — thin wrapper over `shop_memory`; called at the *start* of every session to hydrate context (see §8), and whenever the owner states a standing preference

Every tool that mutates data must be a single DB transaction with clear,
structured error types (`OversellError`, `BelowCostError`,
`UnknownKhataCustomerError`, `AmbiguousProductError`, `DraftNotFoundError`) —
raise these, don't return silent `False`/`None`. The agent surfaces the
message conversationally; the tool is the one place the rule is actually
enforced.

## 5. The control loop & system prompt

Implement a real observe → reason → act → feed-result-back → continue loop
(the Agent SDK gives you this natively — don't reinvent it, but don't let it
run as a single tool-call-then-stop turn either; it must chain multiple tool
calls in one owner message, e.g. "receive 50 Maggi and also tell me what's
low" → two tool calls, one reply).

Your `system_prompt.md` should cover, in the model's own words, not code:
- Who it is (a kirana shop's ops assistant), what it can and can't do
- That it must **never invent** a product, price, GST rate, or stock number — always call a tool
- That it must ask a clarifying question when a request is ambiguous (give 1–2 concrete examples from §3 of the brief) instead of guessing
- That every finalize/charge/payment action should be treated as consequential — confirm ambiguous ones, don't confirm obvious ones (don't make the owner tap "yes" for every line item — that defeats "the chat is the product")
- That standing preferences (payment mode, brand defaults, shop name/GSTIN) should be fetched once per session at start and applied automatically without re-asking

## 6. Solving the 9 hard parts — exact algorithms, not vibes

**6.1 Grounding.** Every product/price/stock fact the model states must have
come from a tool return value in this turn's context, never from training
knowledge or a prior turn's stale number. `resolve_product` and
`add_item_to_draft` are the only entry points into product data — no other
code path may read `products` outside a tool.

**6.2 Oversell guard.** `finalize_bill` must, inside one transaction:
1. `BEGIN IMMEDIATE` (SQLite) to take the write lock up front — don't read-then-lock, that's the race condition.
2. For every `draft_bill_item`, re-read current `qty_on_hand` (not a value cached earlier in the conversation).
3. If any item's `qty` requested exceeds current `qty_on_hand`, **roll back the whole bill** and return a structured shortfall (product, requested, available) for *every* short item at once, not just the first — so the owner can fix the whole bill in one message.
4. Only if every line clears does it decrement stock, insert `bills`/`bill_items`, and commit.

`invoice_no` (`MAX(invoice_no)+1` for the shop) is computed *inside* this same
`BEGIN IMMEDIATE` transaction — no separate locking mechanism needed for it.
`BEGIN IMMEDIATE` takes a reserved lock on the whole SQLite file, not a
per-row lock, so a second concurrent `finalize_bill` simply blocks until the
first commits or rolls back; two transactions can never compute the same
`MAX+1` value at once.

**6.3 GST correctness.** MRP is GST-inclusive (how kirana stores actually
price). Per line item:
```
taxable_value = round(mrp_line_total / (1 + gst_rate/100), 2)   # ROUND_HALF_UP, Decimal, never float
tax_amount    = mrp_line_total - taxable_value
cgst          = round(tax_amount / 2, 2)
sgst          = tax_amount - cgst        # remainder, so cgst+sgst == tax_amount exactly
```
0%-slab items (loose atta/rice/fresh produce) skip tax entirely. Sum all
lines for `subtotal_taxable`, `total_cgst`, `total_sgst`; add a `round_off`
line so `grand_total` lands on the nearest rupee (standard Indian retail
practice) — show it explicitly on the invoice, don't hide it in the total.

**6.4 Multi-turn bills.** `draft_bills`/`draft_bill_items` are the scratch
pad; `bills`/`bill_items` are write-once. Stock is untouched until
`finalize_bill` commits — an abandoned draft must cost nothing.

**6.5 Idempotency.** Two layers, don't conflate them:
- *Transport level*: on every incoming Telegram update, check `update_id`
  against `seen_telegram_updates` before doing anything; insert-then-process,
  same transaction, so a redelivered webhook is a no-op.
- *Business level*: `finalize_bill(draft_id, idempotency_key)` — the caller
  (your loop) generates one key per finalize *intent* (e.g.
  `f"finalize:{draft_id}"`) and passes it through. Before executing, check
  `idempotency_keys`; if present, return the cached `result_json` instead of
  re-running side effects. Insert the key + result in the *same* transaction
  as the bill write, so a crash between "committed" and "responded" can't
  double-bill on retry either.

**6.6 Concurrency.** Two `finalize_bill` calls (or a `receive_stock` and a
`finalize_bill`) touching the same product must serialize. `BEGIN IMMEDIATE`
in SQLite's WAL mode gives you this for free at the DB layer — prove it with
`tests/test_concurrency.py`: fire two concurrent finalize calls against a
product with stock for only one of them, assert exactly one succeeds and
the loser gets a clean oversell error, not a corrupted stock count.

**6.7 Guardrails.** Encode as tool-level checks, each with its own exception:
refuse (don't silently allow) selling below cost — compare the line's
**ex-GST taxable value per unit** (`mrp / (1 + gst_rate/100)`, i.e. what §6.3
already computes) against `cost_price`, which is stored ex-GST; comparing
the GST-*inclusive* MRP straight against `cost_price` is an apples-to-oranges
bug that would falsely trigger on every normal sale. Also refuse deleting
stock rows outright (use `stock_movements` adjustments instead, auditable),
and refuse settling/charging a khata customer who doesn't exist yet — offer
to create them instead of guessing.

**6.8 Real artifacts.** See §9–10 — must be generated by the agent's own
tool calls at request time from live DB data, never a canned template with
placeholder numbers.

**6.9 Memory across sessions.** See §8.

## 7. Telegram integration specifics

- Long-poll everywhere (`Application.run_polling`), dev and prod alike — see §1.
- Map `telegram_chat_id` → `shop_id` once at first contact (seed one shop
  for this assignment); every tool call is scoped to that shop.
- Chunk long replies (bill previews, daily close) instead of hitting
  Telegram's message-length limit.
- Send PDFs/PPTX as Telegram documents (`send_document`), not as links to
  somewhere else.

## 8. Memory system — must survive `/new` and a process restart

`shop_memory` is keyed by `shop_id`, never by conversation/thread id — this
is the whole point of the requirement. At the start of *every* session
(including a fresh `/new` chat), your loop must call `get_shop_preference`
for the known preference keys and inject the results into the system/context
before the first model turn, so "always assume UPI" and "default atta =
Aashirvaad 5kg" apply immediately without the owner repeating themselves.
Setting a preference is a normal tool call (`set_shop_preference`) triggered
by the model recognizing standing-preference language ("always...", "default
... unless I say...") — not a hardcoded phrase match.

## 9. PDF invoice — required fields, in this order

Shop name, GSTIN, address, header — invoice number (sequential per shop) and
date/time — customer name or "Walk-in" — line-item table: description, HSN,
qty+unit, MRP, taxable value, CGST% / CGST ₹, SGST% / SGST ₹, line total —
summary block: subtotal (taxable), total CGST, total SGST, round-off, grand
total — payment mode + reference. Build the layout once as a reusable
`reportlab` Platypus function (a `Table`/`TableStyle` for the line items plus
`Paragraph`s for header/summary blocks) in `documents/invoice_pdf.py`, called
with real bill data at request time. Keep it legible — this is a real signal
the reviewers will actually read.

## 10. PPTX analysis deck — required slides

1. Title (shop name, date range)
2. Sales overview — total revenue, bill count, average bill value
3. Top items — native bar chart, by revenue *and* by quantity
4. Payment mode split — native pie chart
5. GST collected — CGST vs SGST, table by slab
6. Stock health — table of items at/below reorder level
7. Khata outstanding — total credit outstanding, top debtors
8. Insights — 3–5 bullets the **agent generates from the actual numbers**
   (e.g. "Maggi drove 22% of unit sales but only 9% of revenue — consider a
   combo offer") — not a static template sentence.

## 11. Test & validation checklist — don't call it done until every row passes

| # | Scenario | Proves |
|---|---|---|
| 1 | Receive 50 Maggi, cost ₹12, MRP ₹14 | Stock-in tool, grounding |
| 2 | Multi-item bill, then "drop the butter, make it 6 Maggi" mid-build | Multi-turn draft editing |
| 3 | Try to bill 10 of something with 6 in stock | Oversell guard refuses with correct shortfall |
| 4 | Khata: charge ₹500, pay ₹300, ask balance | Ledger correctness |
| 5 | "Send me that bill as a PDF" | Real GST-correct invoice generated live |
| 6 | "Make this week's analysis deck" | Real PPTX with native charts from live data |
| 7 | Set a preference → `/new` chat → repeat a request that depends on it | Durable memory, not context-window memory |
| 8 | Resend the same finalize call/update twice | No double-bill, no double stock decrement |
| 9 | Two concurrent finalize calls racing the same low-stock item | Only one wins; no corruption |
| 10 | Ask to add "atta" when the catalog has both Aashirvaad 5kg and loose atta | Agent asks a clarifying question itself (`AmbiguousProductError` surfaced conversationally) instead of guessing — the requirement in §3 of the brief |

Write `tests/test_gst_math.py` with known input→output pairs, plus the
oversell/idempotency/concurrency tests as real automated tests, not just
manual demo clicks.

## 12. Deployment

Deploy the polling process on Railway/Render/Fly (a `Procfile`/worker dyno
running `python -m app.main`), with `.env` holding the bot token — never
commit it. It must stay live through the review window.

## 13. README (~1 page) — must cover

Harness chosen and why · how the control loop works · your skill/tool
design (a short table is fine) · one paragraph per hard part from §6
explaining your actual solution · how to run locally · the live bot's
`@handle` · known limitations.

## 14. Demo recording script (4–5 min) — record these beats, in order

Receive stock → build a multi-item bill and edit it mid-build → attempt an
oversell and get refused → run a full khata cycle (charge, pay, check
balance) → generate a PDF invoice → generate the analysis deck → set a
preference, start `/new` chat, show it's remembered.

## 15. Stretch goals — only after §11 fully passes, pick at most 1–2

Highest ROI for the effort: (a) a branded invoice template (just better CSS
on what you already built), (b) reorder suggestions from recent sales
velocity (a read-only analytics query, low risk). Lower priority: expiry/FEFO
tracking, voice-note orders, multi-language, barcode lookup, khata reminders
— don't attempt these until the core 9 hard parts and all 8 deliverables are
solid; a shaky stretch goal on top of a shaky core is worse than no stretch
goal.

---

## Now build it

Work phase by phase — schema → tools → control loop/system prompt → Telegram
wiring → hard parts (§6, one at a time, with a passing test before moving on)
→ documents (§9–10) → memory (§8) → full checklist (§11) → README (§13) →
deploy (§12). Don't jump to the demo before every row in §11 passes. When
you hit a genuine design fork (e.g., exactly how to phrase a clarifying
question, exactly how granular a tool should be), make the call yourself and
note the reasoning in the README — the brief says explicitly that this
judgment is part of what's being graded.
