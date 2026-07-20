# Demo recording script (§14) — 4–5 minutes, in this order

Prep once: `/start` the bot, run `python -m scripts.seed_demo_data` so the
catalog exists. Screen-record the Telegram chat.

| # | Beat | Say to the bot | What to point at |
|---|---|---|---|
| 1 | Receive stock | "50 packets of Maggi came in, cost ₹12, MRP ₹14" | New qty confirmed from the tool result; auditable movement |
| 2 | Multi-item bill + edit | "Start a bill: 4 Maggi and 2 Amul Butter" → "Drop the butter, make it 6 Maggi" | Draft preview updates mid-build; stock untouched |
| 3 | Oversell refused | "Add 10 Surf Excel and finalize it, cash" (only 8 in stock) | Refusal cites requested vs available for every short line |
| 4 | Khata cycle | "Put ₹500 on Ramesh's khata" (agent offers to create account → "yes") → "Ramesh paid ₹300" → "Ramesh ka balance?" | Refuses unknown customer first; balance = ₹200 |
| 5 | PDF invoice | "Send me that bill as a PDF" | Real GST invoice lands as a Telegram document — open it |
| 6 | Analysis deck | "Make this week's analysis deck" | PPTX with native charts; insights cite the actual numbers |
| 7 | Durable memory | "Always assume UPI unless I say otherwise" → `/new` → "Bill 2 Parle-G and close it" | Fresh chat, yet the bill finalizes as UPI |

Close by scrolling the invoice + deck, and (optional) showing
`python -m pytest -q` passing for the oversell/idempotency/concurrency proofs.
