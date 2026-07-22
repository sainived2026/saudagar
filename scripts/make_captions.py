"""Generate an .srt subtitle file synced to the demo voiceover.

Each beat's narration is split into short caption cues, and the beat's
[start,end] window is distributed across those cues in proportion to their
length — so the captions track the VO closely without hand-timing every line.
Drop the resulting docs/Saudagar_captions.srt onto the recording in any editor
(CapCut, Clipchamp, Premiere) or upload it to YouTube.

    python -m scripts.make_captions
"""

from __future__ import annotations

import re
from pathlib import Path

_REPO = Path(__file__).resolve().parent.parent
OUT = _REPO / "docs" / "Saudagar_captions.srt"

# (start_sec, end_sec, narration) — mirrors docs/VIDEO_SCRIPT.md beats.
BEATS = [
    (0, 25,
     "Hey everyone. This is Saudagar — an agentic operations assistant that "
     "runs an entire Indian kirana store from a Telegram chat. No web app, no "
     "admin panel, no forms. Built on the Claude Agent SDK, the model "
     "orchestrates typed tools that manage the store's books: inventory, GST "
     "billing, customer credit, analytics, and document generation. There is "
     "no intent router anywhere in the codebase. Let me show you a full day of "
     "shop operations, in plain shopkeeper language."),
    (25, 55,
     "First, goods arrive. I'll record stock the way a real owner speaks: "
     "fifty packets of Maggi came in, cost twelve rupees, MRP fourteen. The "
     "agent resolves the product against the catalog, appends an auditable "
     "stock movement, and bumps the count — all grounded in the database. "
     "Every price, GST slab, and stock number comes from a tool result, never "
     "from the model's imagination."),
    (55, 100,
     "Now a customer arrives at the counter. I'll start a bill with four Maggi "
     "and two Amul Butter. The bill builds as an unfinalized draft — a cart — "
     "so nothing touches stock yet. Here's what separates an agent from a form: "
     "the customer changes their mind mid-bill. Drop the butter, make it six "
     "Maggi. The agent edits the open draft and shows an updated preview. When "
     "I say close it, cash, the finalize runs as a single atomic transaction: "
     "stock decrements, a sequential invoice number is assigned, and the GST "
     "split is computed to the paisa."),
    (100, 130,
     "Let's try to break it. The store has eight packets of Surf Excel, and "
     "I'll ask to bill ten. The tool layer — not the prompt — refuses, and "
     "reports the exact shortfall so I can fix the whole bill in one message. "
     "Stock can never go negative here, even with concurrent bills racing each "
     "other. That's enforced with a database write lock and proven in the "
     "test suite."),
    (130, 170,
     "Khata is the heart of a kirana store — buy now, settle later. Put five "
     "hundred rupees on Ramesh's khata. Notice: Ramesh doesn't have an account "
     "yet, so the agent refuses to guess and asks before creating one. Once I "
     "confirm, it opens the account. Now Ramesh pays three hundred. Balance "
     "check? Exactly two hundred rupees outstanding — an append-only ledger, "
     "so every paisa is traceable."),
    (170, 215,
     "Now the document artifacts. Send me that bill as a PDF — and a real "
     "GST-compliant tax invoice lands in the chat: HSN codes, CGST and SGST "
     "split per line, explicit round-off, sequential invoice number. Next: "
     "make this week's analysis deck. The agent queries live sales, tax, "
     "stock, and credit data, reasons over the numbers, and generates an "
     "eight-slide PowerPoint with native, editable charts — including insights "
     "written from the actual figures, not template filler."),
    (215, 250,
     "Finally, the durable memory test. I'll state a standing preference: "
     "always assume UPI unless I say otherwise. Now I wipe the conversation "
     "with the new-chat command. The context window is gone — but the "
     "preference lives in the database, not the chat. I bill two Parle-G and "
     "say close it, and it finalizes as UPI. The store remembers how its owner "
     "works."),
    (250, 275,
     "Everything you just watched is enforced at the data layer: oversell "
     "guards, GST rounding, business-level idempotency, and concurrency "
     "safety — backed by sixty-two automated tests and a full scripted "
     "checklist run. Saudagar — where the chat is the product. Thanks for "
     "watching."),
]

MAX_CHARS = 84  # ~2 lines of caption


def _split_cues(text: str) -> list[str]:
    """Break narration into caption-sized chunks at sentence/comma boundaries,
    preserving order."""
    text = text.replace("—", "-")  # em-dash → hyphen (safer across players)
    sentences = re.split(r"(?<=[.?!])\s+", text.strip())
    cues, buf = [], ""
    for s in sentences:
        if len(s) > MAX_CHARS:                 # long sentence: flush buf first,
            if buf:                            # then split it on comma/space
                cues.append(buf)
                buf = ""
            while len(s) > MAX_CHARS:
                cut = s.rfind(", ", 0, MAX_CHARS)
                cut = cut + 1 if cut > 20 else s.rfind(" ", 0, MAX_CHARS)
                if cut <= 0:
                    cut = MAX_CHARS
                cues.append(s[:cut].strip())
                s = s[cut:].strip()
            buf = s                            # short remainder carries forward
            continue
        if len(buf) + len(s) + 1 <= MAX_CHARS:
            buf = f"{buf} {s}".strip()
        else:
            if buf:
                cues.append(buf)
            buf = s
    if buf:
        cues.append(buf)
    return cues


def _wrap_two_lines(text: str) -> str:
    if len(text) <= 42:
        return text
    cut = text.rfind(" ", 0, 42)
    return text if cut <= 0 else text[:cut] + "\n" + text[cut + 1:]


def _ts(seconds: float) -> str:
    ms = int(round(seconds * 1000))
    h, ms = divmod(ms, 3_600_000)
    m, ms = divmod(ms, 60_000)
    s, ms = divmod(ms, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def build_srt() -> str:
    blocks, idx = [], 1
    for start, end, text in BEATS:
        cues = _split_cues(text)
        total = sum(len(c) for c in cues) or 1
        span = end - start
        t = float(start)
        for c in cues:
            dur = span * (len(c) / total)
            cue_start, cue_end = t, min(end, t + dur)
            blocks.append(f"{idx}\n{_ts(cue_start)} --> {_ts(cue_end)}\n"
                          f"{_wrap_two_lines(c)}\n")
            idx += 1
            t = cue_end
    return "\n".join(blocks)


if __name__ == "__main__":
    OUT.write_text(build_srt(), encoding="utf-8")
    n = OUT.read_text(encoding="utf-8").count(" --> ")
    print(f"Wrote {n} caption cues to {OUT}")
