"""The Markdown sanitizer that keeps Telegram replies clean."""

from app.telegram.handlers import to_plain_text


def test_strips_bold_and_headings():
    out = to_plain_text("# Bill closed\nDone **✅** Invoice **#2** — 2 x Parle-G = **₹40**")
    assert "**" not in out and "`" not in out
    assert out.splitlines()[0] == "Bill closed"
    assert "₹40" in out and "#2" in out


def test_keeps_currency_and_numbers_intact():
    out = to_plain_text("Ramesh owes **₹200** (₹500 charged, ₹300 paid).")
    assert out == "Ramesh owes ₹200 (₹500 charged, ₹300 paid)."


def test_converts_markdown_table_to_readable_lines():
    md = "| Item | Qty | Total |\n|------|-----|-------|\n| Maggi | 6 | ₹84 |"
    out = to_plain_text(md)
    assert "|---" not in out
    assert "Maggi" in out and "₹84" in out
    # separator row removed
    assert "-----" not in out


def test_normalises_bullets_and_backticks():
    out = to_plain_text("- one\n* two\nrun `python -m app.main`")
    lines = out.splitlines()
    assert lines[0] == "• one"
    assert lines[1] == "• two"
    assert "`" not in out


def test_plain_text_passes_through_unchanged():
    plain = "Bill #3 closed — ₹40, paid by UPI. 🧾"
    assert to_plain_text(plain) == plain


def test_links_become_readable():
    assert to_plain_text("[the bot](https://t.me/x)") == "the bot (https://t.me/x)"
