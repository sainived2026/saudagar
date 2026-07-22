# Saudagar — Design Document

**Supermarket Ops Agent · BigMantra Take-Home**
*Saudagar (सौदागर) — Hindi/Urdu for "merchant." A conversational agent that runs the whole kirana store from Telegram.*

---

## 1. Framing

The brief is explicit about the trap: this is **not** a CRUD app with a chat UI glued on, and it's **not** a regex intent router. The grading signal is entirely in:

1. The **skill/tool surface** you design (nobody hands you a tool list).
2. Whether business rules (oversell, GST, idempotency, khata) live **in the tools**, not the prompt.
3. Whether **memory** genuinely survives outside the context window.
4. Whether the artifacts (PDF invoice, PPTX deck) are **really generated**, not faked.

Saudagar leans into a specific idea: build the agent's capability surface the same way Claude Code itself is built — a small set of **thin, composable tools** (DB primitives) plus a set of **Skill files** (markdown instructions the model reads to know *how* and *when* to combine tools for a given job — inventory, billing, khata, analytics, documents). This mirrors the Claude Agent SDK's native skills mechanism, so it's not just an architectural metaphor — it's literally how the SDK expects capability to be organized. It also directly answers "how do you decide what the skills are," which is the thing the brief says it's grading.

---

## 2. Harness decision

**Claude Agent SDK (Python), deployed as a Telegram webhook service.**

| Option | Verdict |
|---|---|
| **Claude Agent SDK** | ✅ Chosen. Native skills (markdown capability files) + custom in-process tools map 1:1 onto "author the skills and tools." Built-in agent loop (observe → reason → act → feed back → continue) removes the need to hand-roll orchestration. Extended thinking helps with ambiguous, multi-step requests ("drop the butter, make it 6 Maggi"). |
| Vercel AI SDK | Viable, stronger if the deliverable were a web app. Weaker "skills" story — you'd hand-roll the capability-file convention yourself. |
| LangGraph / node-per-command | Explicitly disallowed by the brief ("misreads the task") — a graph node per intent is the regex router in a trenchcoat. |

Python over TypeScript specifically because the artifact generators (`reportlab`/`weasyprint` for GST PDF invoices, `python-pptx` + `matplotlib` for the analysis deck) and `python-telegram-bot` are the most mature options for this exact deliverable set, and the Claude Agent SDK has a first-class Python SDK.

---

## 3. High-level architecture

```mermaid
flowchart LR
    subgraph Telegram
        Owner((Shop Owner))
    end

    Owner <--> TGBot[Telegram Bot\nwebhook, python-telegram-bot]

    subgraph Saudagar Service
        TGBot --> Session[Session Router\nresolve shop_id, chat_id, update_id]
        Session --> Agent[Claude Agent SDK\ncontrol loop]
        Agent <--> Skills[Skill files\ninventory / billing / credit /\nanalytics / documents / memory]
        Agent <--> Tools[Tool layer\ntyped functions, own their transactions]
        Tools --> DB[(Postgres\nWAL + row locks)]
        Tools --> Docs[Artifact generators\nPDF invoice · PPTX deck]
    end

    Docs --> TGBot
    DB -.persists across restarts.-> DB
```

**Control loop** (per inbound Telegram update): dedupe on `update_id` → load shop context + standing preferences from `memory` tool (outside conversation history) → hand the message to the Agent SDK loop → model calls tools, sees results, chains further calls within the same turn as needed → final natural-language reply + optional file (PDF/PPTX) sent back to Telegram.

---

## 4. Data model

Postgres in production (Neon/Supabase, row-level locking, survives restarts by design); SQLite (WAL mode) acceptable for local dev — the schema is written to work on both via SQLAlchemy.

```mermaid
erDiagram
    SHOP ||--o{ PRODUCT : stocks
    SHOP ||--o{ CUSTOMER : has
    SHOP ||--o{ BILL : issues
    SHOP ||--|| PREFERENCES : has
    PRODUCT ||--o{ STOCK_LEDGER : "moves via"
    PRODUCT ||--o{ BILL_ITEM : "sold as"
    BILL ||--o{ BILL_ITEM : contains
    CUSTOMER ||--o{ KHATA_ENTRY : accrues
    BILL ||--o| KHATA_ENTRY : "may create"
    TELEGRAM_UPDATE ||--|| BILL : "idempotency key for finalize"

    SHOP {
        uuid id PK
        text name
        text gstin
        text default_payment_mode
    }
    PRODUCT {
        uuid id PK
        uuid shop_id FK
        text sku_name
        text unit "kg/g/l/ml/packet/dozen/piece"
        text hsn_code
        numeric gst_slab "0/5/12/18"
        numeric cost_price
        numeric mrp
        numeric qty_on_hand
        numeric reorder_level
        int version "optimistic lock"
    }
    STOCK_LEDGER {
        uuid id PK
        uuid product_id FK
        text reason "receive/sale/adjust"
        numeric delta_qty
        uuid ref_bill_id FK "nullable"
        timestamptz created_at
    }
    BILL {
        uuid id PK
        uuid shop_id FK
        text status "draft/finalized/void"
        text payment_mode
        text payment_ref
        text idempotency_key UK
        numeric taxable_total
        numeric cgst_total
        numeric sgst_total
        numeric grand_total
        timestamptz finalized_at
    }
    BILL_ITEM {
        uuid id PK
        uuid bill_id FK
        uuid product_id FK
        numeric qty
        numeric unit_price
        numeric gst_slab
    }
    CUSTOMER {
        uuid id PK
        uuid shop_id FK
        text name
        numeric khata_balance
    }
    KHATA_ENTRY {
        uuid id PK
        uuid customer_id FK
        text kind "credit_sale/payment"
        numeric amount
        uuid ref_bill_id FK "nullable"
        timestamptz created_at
    }
    PREFERENCES {
        uuid shop_id FK
        jsonb data "default_payment, preferred_brands, invoice_header..."
        timestamptz updated_at
    }
    TELEGRAM_UPDATE {
        bigint update_id PK
        uuid shop_id
        timestamptz processed_at
    }
```

Key choices:
- **`STOCK_LEDGER` is append-only**, `PRODUCT.qty_on_hand` is a maintained projection updated in the same transaction as each ledger row → every stock change is auditable, and oversell/negative-stock is enforced with a DB `CHECK (qty_on_hand >= 0)` constraint, not application logic.
- **Bills are drafts until finalized** — `BILL_ITEM` rows accumulate freely (add/edit/drop) while `status = 'draft'`; stock only moves at `finalize_bill`, inside one transaction with the ledger insert.
- **`idempotency_key` is unique** on `BILL` — `finalize_bill(bill_id, idempotency_key)` upserts against it; a Telegram-redelivered "finalize" hits the unique constraint and returns the already-finalized bill instead of re-decrementing stock.
- **`PREFERENCES` is a separate table keyed by `shop_id`**, not chat history — loaded by a tool at the start of every turn. This is the literal mechanism for "memory outside the context window."

---

## 5. Skills & tools

Skills are markdown capability files (Claude Agent SDK skill convention) — each describes *when* to engage and *which* tools to call in what order, in plain instructions, not code. Tools are small, typed, and each **owns its own DB transaction** so a business rule can never be satisfied by "the prompt said so."

| Skill file | Engages when | Tools it orchestrates |
|---|---|---|
| `inventory-skill.md` | Stock in, stock queries, low-stock, new product | `receive_stock`, `get_stock`, `list_low_stock`, `upsert_product` |
| `billing-skill.md` | Cutting/editing/finalizing a bill | `start_bill`, `add_bill_item`, `remove_bill_item`, `price_preview`, `finalize_bill`, `void_bill` |
| `credit-skill.md` (khata) | Credit sale, payment, balance check | `khata_charge`, `khata_pay`, `khata_balance` |
| `analytics-skill.md` | Daily close, sales/stock questions, deck request | `daily_close`, `sales_summary`, `top_items`, `generate_analysis_deck` |
| `documents-skill.md` | "send as PDF", invoice requests | `render_invoice_pdf` |
| `memory-skill.md` | Session start, preference changes | `get_preferences`, `set_preference` |

Representative tool contracts (illustrative signatures, not final code):

```python
def add_bill_item(bill_id: UUID, product_query: str, qty: Decimal, unit: str) -> BillItemResult:
    """
    Resolves product_query against PRODUCT (fuzzy + unit-aware).
    Ambiguous match (e.g. "atta" -> packaged vs loose) -> raises
    ClarificationNeeded(options=[...]) which the AGENT surfaces as a
    question. Never silently guesses.
    Grounds price/GST from PRODUCT row only — no model-invented prices.
    """

def finalize_bill(bill_id: UUID, idempotency_key: str, payment_mode: str, payment_ref: str | None) -> Bill:
    """
    Single transaction:
      1. SELECT ... FOR UPDATE on every PRODUCT row referenced (locked in a
         fixed, deterministic order = product_id ascending, to avoid deadlocks
         under concurrent bills).
      2. Re-check qty_on_hand >= requested qty for every line; if any line
         fails -> raise OversellError (whole finalize rejected, nothing partial).
      3. Insert STOCK_LEDGER rows + decrement qty_on_hand.
      4. Compute CGST/SGST per line from PRODUCT.gst_slab, round bill total
         per GST rounding rule, set BILL.status = 'finalized'.
      5. Upsert on idempotency_key: if it already exists, return the existing
         finalized bill unchanged instead of repeating steps 1-4.
    """

def khata_charge(customer_name: str, amount: Decimal, ref_bill_id: UUID | None) -> KhataResult:
    """Refuses if customer doesn't exist and creation wasn't explicit."""

def khata_pay(customer_name: str, amount: Decimal) -> KhataResult:
    """Refuses (doesn't clamp) a payment that would push balance negative
    beyond a small configurable tolerance -> agent asks for confirmation."""
```

**Guardrail placement.** Every refusal case in the brief — oversell, sell-below-cost, delete stock, settle a nonexistent khata — is a checked precondition *inside* the tool function, expressed as a typed exception the agent must handle conversationally (ask/confirm/refuse), not a rule the model is trusted to remember.

---

## 6. The hard parts, addressed

| Hard part | Mechanism |
|---|---|
| **Grounding** | Every price/GST/stock fact the model states is the return value of a tool call in the same turn. No tool = no fact. System skill instructions explicitly forbid stating a number without a preceding tool call. |
| **Oversell guard** | `CHECK (qty_on_hand >= 0)` constraint + row-locked re-validation inside `finalize_bill` (§5). Enforced at the data layer — impossible to bypass even if the agent misbehaves. |
| **GST correctness** | `PRODUCT.hsn_code` + `gst_slab` are the single source of truth. Intra-state assumed (shop + customer same state) → CGST = SGST = slab/2 per line. Line-level rounding to paise, bill-level rounding to nearest ₹1 using standard round-half-up, itemized breakup rendered on every bill and the PDF. |
| **Multi-turn bills** | `BILL.status='draft'` + `BILL_ITEM` CRUD tools; nothing touches `STOCK_LEDGER`/`qty_on_hand` until `finalize_bill`. Editing ("drop the butter, make it 6 Maggi") is just item CRUD on the still-open draft. |
| **Idempotency** | `BILL.idempotency_key` unique constraint, derived from Telegram's `update_id` for the finalize message. Also a `TELEGRAM_UPDATE` dedupe table so *any* redelivered update (not just finalize) short-circuits before reaching the agent loop at all. |
| **Concurrency** | Postgres transactions with `SELECT ... FOR UPDATE`, rows locked in deterministic `product_id` order for every multi-item operation (bill finalize, stock receive) to prevent deadlocks. `PRODUCT.version` optimistic-lock column as a second line of defense for non-transactional paths. |
| **Guardrails** | Typed exceptions (`OversellError`, `BelowCostError`, `UnknownKhataCustomer`, `NoSuchStockToDelete`) raised by tools; skill files instruct the agent to turn each into a confirm-or-refuse conversational turn, never a silent auto-correct. |
| **Real artifacts** | `render_invoice_pdf` (ReportLab/WeasyPrint, GST-compliant layout: HSN table, CGST/SGST columns, shop GSTIN from `PREFERENCES`) and `generate_analysis_deck` (python-pptx + matplotlib charts rendered to PNG then embedded — sales trend, top items, stock health, GST collected) — both pull straight from the DB, zero hardcoded content. |
| **Memory across sessions** | `PREFERENCES` table keyed by `shop_id`, not by Telegram chat/thread. `get_preferences` tool runs at the *start of every turn* (not just session start) and its result is injected into context fresh each time — a `/new` chat has zero conversation history but the tool call still returns the same row. `set_preference("default_payment", "UPI")` writes through immediately. |

---

## 7. Repo structure

```
saudagar/
  bot/
    webhook.py            # FastAPI + python-telegram-bot webhook entrypoint
    session.py             # update_id dedupe, shop resolution
  agent/
    runner.py               # Claude Agent SDK wiring, control loop
    skills/
      inventory-skill.md
      billing-skill.md
      credit-skill.md
      analytics-skill.md
      documents-skill.md
      memory-skill.md
    tools/
      inventory.py
      billing.py
      credit.py
      analytics.py
      documents.py
      memory.py
  domain/
    models.py                # SQLAlchemy models (§4 schema)
    gst.py                    # slab lookup, CGST/SGST split, rounding
  artifacts/
    invoice_pdf.py
    analysis_pptx.py
  db/
    migrations/               # Alembic
  tests/
    test_oversell.py
    test_idempotent_finalize.py
    test_concurrent_bills.py
    test_gst_rounding.py
  README.md
  docker-compose.yml           # postgres + app
```

---

## 8. Deployment

- **Runtime:** FastAPI app (webhook, not long-poll — cleaner idempotency story since Telegram guarantees `update_id` ordering per delivery) on Fly.io or Railway (always-on, needed since the bot must stay live for review).
- **DB:** managed Postgres (Neon/Supabase free tier) so it survives restarts/redeploys.
- **Secrets:** `TELEGRAM_BOT_TOKEN`, `ANTHROPIC_API_KEY`, `DATABASE_URL` as platform env vars — never committed.
- **Observability:** structured logs per tool call (tool name, args, shop_id, latency) — cheap and demonstrates the control loop is real when reviewers read logs.

---

## 9. Demo script (maps to the required 4–5 min recording)

1. **Receive stock** — "50 packets of Maggi came in, cost ₹12, MRP ₹14" → `receive_stock` → ledger + qty bump shown.
2. **Multi-item bill + edit** — build a bill, then "drop the butter, make it 6 Maggi" → item CRUD on the draft, still unfinalized.
3. **Oversell guard** — try to bill more than on hand → refused at tool layer with the real stock number.
4. **Khata cycle** — credit sale, balance check, partial payment.
5. **PDF invoice** — "send me that bill as a PDF" → real GST-broken-down invoice file lands in Telegram.
6. **Analysis deck** — "make this week's sales analysis deck" → PPTX with real charts.
7. **Memory** — set a preference ("default atta = Aashirvaad 5kg"), start a `/new` chat, ask something that depends on it → still remembered.

---

## 10. Stretch (post-MVP, time permitting)

Priority order if time remains: **branded invoice template** (cheap, high visual payoff for review) → **reorder suggestions from sales velocity** (reuses `STOCK_LEDGER` data already being recorded, no new schema) → **khata payment reminders** (simple scheduled job) → voice-note orders / multi-language / barcode last, since they pull in new I/O surfaces (Whisper, i18n, vision) disproportionate to the signal they add for this grading rubric.

---

## 11. Open questions to raise with BigMantra

Per the brief's own line ("knowing what to ask is part of the signal") — worth sending before or alongside the submission:

1. Single-shop or multi-tenant? (Schema above is multi-tenant-ready via `shop_id`; scope can be trimmed to one shop if that's out of scope.)
2. Is inter-state GST (IGST) in scope, or is intra-state CGST/SGST sufficient?
3. Any constraint on hosting cost/provider, or is any always-on host fine for the review window?
