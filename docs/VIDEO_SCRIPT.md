# Saudagar — Unified Demo & Video Recording Script (4½ min)

This document merges the **voiceover script** (for ElevenLabs generation) and the **beat-by-beat action shot list** (for screen recording) into a single production guide for the **Saudagar (Supermarket Ops Agent)** demo video.

---

## Overview & Video Specs

- **Target Duration:** 4 minutes 30 seconds (Max limit: 5 minutes)
- **Target Voice Profile:** ElevenLabs — Style: *Confident, warm, measured pace (~145 wpm), professional product walkthrough*
- **Screen Recording:** Telegram Desktop (@SaudagarKiranaBot), window zoomed (`Ctrl` + `=` twice)
- **Pre-requisites:**
  1. Fresh DB instance (`python -m app.main`)
  2. Send `/start` to initialize chat
  3. Seed catalog data: `python -m scripts.seed_demo_data`
  4. Perform one dry-run to verify speed

---

## Part 1 — Voiceover & Screen Action Alignment

### Beat 1: Opening & Architectural Framing (0:00 – 0:25)

**ElevenLabs Audio Prompt (VO-1):**
> "Hey Everyone, This is Saudagar — an agentic operations assistant that runs an entire Indian kirana store from a Telegram chat. No web app, no admin panel, no forms. Built on the Claude Agent SDK, the model orchestrates twenty-eight typed tools that manage the store's books: inventory, GST billing, customer credit, analytics, and document generation. There is no intent router or regex dispatcher anywhere in the codebase. Let me show you a full day of shop operations in plain shopkeeper language."

**On-Screen Actions:**
- Show Telegram Desktop open with the `@SaudagarKiranaBot` chat window.
- Slow-scroll over the `/start` welcome banner detailing the capabilities.

---

### Beat 2: Receiving Stock & Grounding (0:25 – 0:55)

**ElevenLabs Audio Prompt (VO-2):**
> "First, goods arrive at the store. I'll record stock the way a real shop owner speaks: 'fifty packets of Maggi came in, cost twelve rupees, MRP fourteen'. The agent resolves the product against the catalog, appends an auditable stock movement, and bumps the inventory count — all grounded in the database. Every price, GST slab, and stock number in its reply comes strictly from a tool result, never from the model's imagination."

**On-Screen Actions:**
- **Type in Telegram:** `50 packets of Maggi came in, cost ₹12, MRP ₹14`
- **Agent Response:** Shows stock movement confirmation (+50 Maggi), cost ₹12, MRP ₹14, and new total on hand.

---

### Beat 3: Multi-Item Billing & Mid-Build Edits (0:55 – 1:40)

**ElevenLabs Audio Prompt (VO-3):**
> "Now, a customer arrives at the counter. I'll start a bill with four Maggi and two Amul Butter. The bill builds as an unfinalized draft — a cart — so nothing touches stock yet. Now, here's what separates an agent from a static form: the customer changes their mind mid-bill. 'Drop the butter, make it six Maggi'. The agent edits the open draft and displays an updated preview. When I say 'close it, cash', the finalize executes as a single atomic transaction: stock decrements, a sequential invoice number is assigned, and the GST split is calculated to the paisa."

**On-Screen Actions:**
1. **Type in Telegram:** `Start a bill: 4 Maggi and 2 Amul Butter` $\rightarrow$ Wait for cart preview.
2. **Type in Telegram:** `Actually drop the butter, and make it 6 Maggi` $\rightarrow$ Wait for updated cart preview.
3. **Type in Telegram:** `That's all — close the bill, cash` $\rightarrow$ Confirmation of finalized Bill #1 with cash payment.

---

### Beat 4: The Oversell Guard (1:40 – 2:10)

**ElevenLabs Audio Prompt (VO-4):**
> "Let's try to break it. The store has eight packets of Surf Excel in stock, and I'll ask to bill ten. The tool layer — not the system prompt — refuses the transaction, and reports the exact shortfall so I can fix the whole bill in one message. Stock can never go negative here, even with concurrent bills racing each other. That's enforced at the database layer with write-locking and proven in our automated test suite."

**On-Screen Actions:**
- **Type in Telegram:** `Customer wants 10 Surf Excel — bill all 10 and finalize it, cash`
- **Agent Response:** Tool-layer refusal message explaining that only 8 Surf Excel are available (requested 10, short by 2).

---

### Beat 5: Khata Customer Credit Ledger (2:10 – 2:50)

**ElevenLabs Audio Prompt (VO-5):**
> "Khata is the heart of a local kirana store — buy now, settle later. 'Put five hundred rupees on Ramesh's khata'. Notice: Ramesh doesn't have an account yet, so the agent refuses to guess and asks before creating one. Once I confirm, it opens the account. Now Ramesh pays three hundred rupees. Balance check? Exactly two hundred rupees outstanding. It's an append-only ledger, so every single paisa is traceable."

**On-Screen Actions:**
1. **Type in Telegram:** `Put ₹500 on Ramesh's khata` $\rightarrow$ Agent asks: *"Ramesh has no khata account. Create one?"*
2. **Type in Telegram:** `Yes, create Ramesh's account and put the 500 on it` $\rightarrow$ Account opened and ₹500 charged.
3. **Type in Telegram:** `Ramesh just paid ₹300` $\rightarrow$ Payment recorded.
4. **Type in Telegram:** `What's Ramesh's balance?` $\rightarrow$ Shows ₹200 outstanding balance.

---

### Beat 6: Live Document Generation (PDF & PPTX) (2:50 – 3:35)

**ElevenLabs Audio Prompt (VO-6):**
> "Now for the document artifacts. 'Send me that bill as a PDF' — and a real GST-compliant tax invoice lands directly in the chat: HSN codes, CGST and SGST split per line, explicit round-off, and sequential invoice number. Next: 'Make this week's analysis deck'. The agent queries live sales, tax, stock, and credit data, reasons over the numbers, and generates an eight-slide PowerPoint deck with native, editable charts — including strategic insights written directly from the figures, not template filler."

**On-Screen Actions:**
1. **Type in Telegram:** `Send me that last bill as a PDF` $\rightarrow$ Bot sends `invoice_00001.pdf`.
   - *Action:* Open the PDF on screen for 4 seconds, highlighting the HSN and GST tax table.
2. **Type in Telegram:** `Make this week's analysis deck` $\rightarrow$ Bot sends `analysis_2026-07-20_to_2026-07-26.pptx`.
   - *Action:* Open PowerPoint, flip through Slide 2 (Sales Overview), Slide 3 (Top Items Bar Chart), Slide 4 (Payment Pie Chart), and Slide 8 (Data-driven Insights).

---

### Beat 7: Durable Memory Across Sessions (3:35 – 4:10)

**ElevenLabs Audio Prompt (VO-7):**
> "Finally, the durable memory test. I'll state a standing preference: 'always assume UPI payment unless I say otherwise'. Now I wipe the conversation window completely using the '/new' command. The context window is gone — but the preference lives in the SQLite database, not the chat. I bill two Parle-G and say close it… and it automatically finalizes as UPI. The store genuinely remembers how its owner works."

**On-Screen Actions:**
1. **Type in Telegram:** `From now on always assume UPI payment unless I say otherwise` $\rightarrow$ Agent confirms preference saved.
2. **Type in Telegram:** `/new` $\rightarrow$ Fresh chat session started.
3. **Type in Telegram:** `Bill 2 Parle-G and close the bill` $\rightarrow$ Agent finalizes bill as **UPI** automatically. Zoom briefly on `"Payment: UPI"`.

---

### Beat 8: System Verification & Closing (4:10 – 4:35)

**ElevenLabs Audio Prompt (VO-8):**
> "Everything you just watched is enforced at the data layer: oversell guards, GST rounding, business-level idempotency, and concurrency protection — backed by forty-five automated unit tests and a full scripted checklist run. Saudagar — where the chat is the product. Thanks for watching."

**On-Screen Actions:**
- Switch window briefly to Terminal showing `python -m pytest` output: **`45 passed in 3.6s`**.
- Switch back to Telegram chat as closing frame.

---

## Part 2 — Post-Production & Assembly Checklist

1. **Audio Laydown:** Drop ElevenLabs MP3 clips (`VO-1` to `VO-8`) onto the audio track in your video editor (CapCut, DaVinci, or Clipchamp).
2. **Trim Latency Gaps:** Cut out any waiting periods between typing a message and receiving the Telegram response so the video moves quickly.
3. **Pacing:** Align each voiceover clip with the corresponding action on screen.
4. **Captions:** A ready-made subtitle file synced to this voiceover is in
   `docs/Saudagar_captions.srt` (regenerate with `python -m scripts.make_captions`).
   Drag it onto the timeline in CapCut/Clipchamp/Premiere, or upload it
   alongside the video on YouTube — nudge the track ±0.5s to line up with your
   actual audio. Style tip: bottom-centre, bold, semi-transparent black box.
5. **Export Settings:**
   - **Resolution:** 1080p (1920x1080)
   - **Framerate:** 30 fps or 60 fps
   - **Format:** MP4 (H.264 / AAC)
