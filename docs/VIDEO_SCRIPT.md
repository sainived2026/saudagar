# Saudagar — Demo Video (4½ min)

Part 1 is the **voiceover script** (feed each block to ElevenLabs as its own
clip — recommended voice style: confident, warm, measured pace ~145 wpm;
"professional product-walkthrough", not hype). Part 2 is the **shot list**
telling you exactly what to do on screen under each narration block.

---

## Part 1 — Voiceover script

### VO-1 · Opening (0:00–0:25)

This is Saudagar — an agent that runs an entire Indian kirana store from a
Telegram chat. No web app, no admin panel, no forms. It's built on the Claude
Agent SDK: the model orchestrates twenty-eight typed tools that own the
store's books — inventory, GST billing, customer credit, analytics, and
document generation. There is no intent router anywhere in the codebase. Let
me show you a full day of shop operations, in plain shopkeeper language.

### VO-2 · Receiving stock (0:25–0:55)

First, goods arrive. I'll tell it the way a real owner would — fifty packets
of Maggi came in, cost twelve rupees, MRP fourteen. The agent resolves the
product against the catalog, records an auditable stock movement, and updates
the count — all grounded in the database. Every number you see in its reply
came from a tool result, never from the model's imagination.

### VO-3 · Building and editing a bill (0:55–1:40)

Now a customer at the counter. I'll start a bill with four Maggi and two Amul
Butter. The bill builds as a draft — a cart — so nothing touches stock yet.
And here's the part that separates an agent from a form: the customer changes
their mind mid-bill. Drop the butter, make it six Maggi. The agent edits the
open draft and shows the updated preview. When I say close it as cash, the
finalize runs as a single atomic transaction — stock decrements, a sequential
invoice number is assigned, and the GST split is computed to the paisa.

### VO-4 · The oversell guard (1:40–2:10)

Let's try to break it. The store has eight packets of Surf Excel, and I'll
ask it to bill ten. The tool layer — not the prompt — refuses, and tells me
exactly what's available so I can fix the whole bill in one message. Stock
can never go negative here, even with two bills racing each other; that's
enforced with a database write lock and proven in the automated test suite.

### VO-5 · Khata — customer credit (2:10–2:50)

Khata is the heart of a kirana store — customers buy now, settle later. Put
five hundred rupees on Ramesh's khata. Notice: Ramesh doesn't have an account
yet, so the agent refuses to guess and asks before creating one. Now Ramesh
pays three hundred. Balance? Two hundred rupees outstanding — an append-only
ledger, so every paisa is traceable.

### VO-6 · Real documents (2:50–3:35)

Now the artifacts. Send me that bill as a PDF — and a real, GST-correct tax
invoice lands in the chat: HSN codes, CGST and SGST split per line, explicit
round-off, sequential invoice number. Next: make this week's analysis deck.
The agent pulls live sales, tax, stock, and credit data, reasons over the
numbers, and builds an eight-slide PowerPoint with native editable charts —
including insights it wrote from the actual figures, not template filler.

### VO-7 · Memory that survives (3:35–4:10)

Last — the memory test. I'll set a standing preference: always assume UPI
unless I say otherwise. Now I wipe the conversation completely with a new
chat. The context window is gone — but the preference lives in the store's
database, not the chat. I bill two Parle-G and just say close it… and it
finalizes as UPI. The store remembers how its owner works.

### VO-8 · Close (4:10–4:35)

Everything you just watched is enforced at the data layer: oversell guards,
GST math, idempotent finalize, concurrency safety — each backed by
forty-five automated tests, plus a scripted end-to-end run of the full
scenario checklist. Saudagar — the chat is the product. Thanks for watching.

---

## Part 2 — Shot list (what to do on screen)

Record Telegram Desktop (bot chat @SaudagarKiranaBot), window zoomed
(Ctrl + = twice). Before recording: fresh DB, `/start`, then
`python -m scripts.seed_demo_data`. Do one dry run first.

| VO block | Your actions on screen |
|---|---|
| VO-1 | Show the bot chat open, `/start` welcome visible. Slow scroll. |
| VO-2 | Type: `50 packets of Maggi came in, cost ₹12, MRP ₹14` → wait for reply. |
| VO-3 | Type: `Start a bill: 4 Maggi and 2 Amul Butter` → reply. Type: `Drop the butter, make it 6 Maggi` → reply. Type: `Close it, cash` → invoice confirmation. |
| VO-4 | Type: `Bill 10 Surf Excel and finalize, cash` → refusal citing 8 in stock. |
| VO-5 | Type: `Put ₹500 on Ramesh's khata` → it asks to create account. Type: `Yes, create it` → confirm. Type: `Ramesh paid ₹300` → confirm. Type: `Ramesh's balance?` → ₹200. |
| VO-6 | Type: `Send me that bill as a PDF` → PDF arrives; OPEN it, hold 4s on the tax table. Type: `Make this week's analysis deck` → PPTX arrives; open, flip through slides 2-3-4 and the Insights slide. |
| VO-7 | Type: `Always assume UPI unless I say otherwise` → confirm. Send `/new`. Type: `Bill 2 Parle-G and close it` → bill shows Payment: UPI. Zoom on "UPI". |
| VO-8 | Optional: terminal with `python -m pytest -q` → `45 passed`. End on the chat. |

**Assembly (Clipchamp / CapCut / DaVinci):** drop the screen recording on the
timeline, lay each ElevenLabs clip at its timestamp, trim dead waiting time
(cut to when replies land), keep total ≤ 5:00, export 1080p MP4.
