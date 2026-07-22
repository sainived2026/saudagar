"""Weekly analysis deck — python-pptx with NATIVE chart objects (§10).

Slides: 1 title · 2 sales overview · 3 top items (native bar charts, revenue
AND quantity) · 4 payment split (native pie) · 5 GST by slab (table) ·
6 stock health (table) · 7 khata outstanding (table) · 8 insights — bullets
the AGENT derived from the actual numbers, passed in by the tool call.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pptx import Presentation
from pptx.chart.data import CategoryChartData
from pptx.dml.color import RGBColor
from pptx.enum.chart import XL_CHART_TYPE, XL_LABEL_POSITION, XL_LEGEND_POSITION
from pptx.util import Emu, Inches, Pt

_ACCENT = RGBColor(0xC0, 0x50, 0x2D)   # terracotta
_DARK = RGBColor(0x2B, 0x2B, 0x2B)
_MUTED = RGBColor(0x66, 0x66, 0x66)


def _blank_slide(prs: Presentation):
    return prs.slides.add_slide(prs.slide_layouts[6])


def _add_title(slide, text: str, subtitle: str | None = None):
    box = slide.shapes.add_textbox(Inches(0.5), Inches(0.3), Inches(9.0), Inches(1.0))
    tf = box.text_frame
    tf.text = text
    p = tf.paragraphs[0]
    p.font.size = Pt(28)
    p.font.bold = True
    p.font.color.rgb = _DARK
    if subtitle:
        sub = tf.add_paragraph()
        sub.text = subtitle
        sub.font.size = Pt(13)
        sub.font.color.rgb = _MUTED
    return box


def _add_table(slide, headers: list[str], rows: list[list[str]],
               top_in: float = 1.5, height_in: float = 4.5):
    n_rows, n_cols = len(rows) + 1, len(headers)
    shape = slide.shapes.add_table(
        n_rows, n_cols, Inches(0.5), Inches(top_in), Inches(9.0),
        Inches(min(height_in, 0.4 * n_rows + 0.2)),
    )
    table = shape.table
    for c, header in enumerate(headers):
        cell = table.cell(0, c)
        cell.text = header
        cell.text_frame.paragraphs[0].font.bold = True
        cell.text_frame.paragraphs[0].font.size = Pt(12)
    for r, row in enumerate(rows, start=1):
        for c, value in enumerate(row):
            cell = table.cell(r, c)
            cell.text = str(value)
            cell.text_frame.paragraphs[0].font.size = Pt(11)
    return shape


def _style_bar_chart(chart, number_format: str = "#,##0"):
    chart.has_legend = False
    plot = chart.plots[0]
    plot.has_data_labels = True
    plot.data_labels.number_format = number_format
    plot.data_labels.number_format_is_linked = False
    plot.data_labels.font.size = Pt(9)
    for series in plot.series:
        series.format.fill.solid()
        series.format.fill.fore_color.rgb = _ACCENT


def build_analysis_deck(
    shop: dict[str, Any],
    summary: dict[str, Any],
    gst: dict[str, Any],
    low_stock: list[dict[str, Any]],
    khata: dict[str, Any],
    insights: list[str],
    out_dir: str | Path,
) -> str:
    """Assemble the 8-slide deck from live DB aggregates; returns the file path."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"analysis_{summary['start_date']}_to_{summary['end_date']}.pptx"

    prs = Presentation()

    # 1 — Title
    slide = _blank_slide(prs)
    box = slide.shapes.add_textbox(Inches(0.7), Inches(2.2), Inches(8.6), Inches(2.5))
    tf = box.text_frame
    tf.text = shop["name"]
    tf.paragraphs[0].font.size = Pt(40)
    tf.paragraphs[0].font.bold = True
    tf.paragraphs[0].font.color.rgb = _DARK
    p = tf.add_paragraph()
    p.text = "Sales & Operations Analysis"
    p.font.size = Pt(22)
    p.font.color.rgb = _ACCENT
    p = tf.add_paragraph()
    p.text = f"{summary['start_date']}  to  {summary['end_date']}"
    p.font.size = Pt(16)
    p.font.color.rgb = _MUTED

    # 2 — Sales overview
    slide = _blank_slide(prs)
    _add_title(slide, "Sales Overview")
    stats = [
        ("Total revenue", f"Rs. {summary['revenue']:,.2f}"),
        ("Bills issued", f"{summary['bill_count']}"),
        ("Average bill value", f"Rs. {summary['average_bill_value']:,.2f}"),
        ("Tax collected (CGST+SGST)", f"Rs. {summary['tax_collected']:,.2f}"),
    ]
    for i, (label, value) in enumerate(stats):
        col, row = i % 2, i // 2
        card = slide.shapes.add_textbox(
            Inches(0.6 + col * 4.6), Inches(1.7 + row * 1.6), Inches(4.2), Inches(1.3)
        )
        tf = card.text_frame
        tf.text = value
        tf.paragraphs[0].font.size = Pt(30)
        tf.paragraphs[0].font.bold = True
        tf.paragraphs[0].font.color.rgb = _ACCENT
        p = tf.add_paragraph()
        p.text = label
        p.font.size = Pt(13)
        p.font.color.rgb = _MUTED

    # 3 — Top items: two native bar charts (revenue AND quantity)
    slide = _blank_slide(prs)
    _add_title(slide, "Top Items")
    by_rev = summary["top_items_by_revenue"][:5]
    by_units = summary["top_items_by_units"][:5]
    if not by_rev and not by_units:
        note = slide.shapes.add_textbox(Inches(0.7), Inches(3.0), Inches(8.6), Inches(1.0))
        note.text_frame.text = "No sales recorded in this period."
        note.text_frame.paragraphs[0].font.size = Pt(18)
        note.text_frame.paragraphs[0].font.color.rgb = _MUTED
    if by_rev:
        data = CategoryChartData()
        data.categories = [i["product_name"] for i in by_rev]
        data.add_series("Revenue (Rs.)", [i["revenue"] for i in by_rev])
        gframe = slide.shapes.add_chart(
            XL_CHART_TYPE.BAR_CLUSTERED, Inches(0.4), Inches(1.5), Inches(4.5), Inches(5.0), data
        )
        gframe.chart.has_title = True
        gframe.chart.chart_title.text_frame.text = "By revenue"
        _style_bar_chart(gframe.chart, "#,##0.00")
    if by_units:
        data = CategoryChartData()
        data.categories = [i["product_name"] for i in by_units]
        data.add_series("Units sold", [i["units"] for i in by_units])
        gframe = slide.shapes.add_chart(
            XL_CHART_TYPE.BAR_CLUSTERED, Inches(5.1), Inches(1.5), Inches(4.5), Inches(5.0), data
        )
        gframe.chart.has_title = True
        gframe.chart.chart_title.text_frame.text = "By quantity"
        _style_bar_chart(gframe.chart)

    # 4 — Payment mode split: native pie chart
    slide = _blank_slide(prs)
    _add_title(slide, "Payment Mode Split")
    split = [m for m in summary["payment_split"] if m["amount"] > 0]
    if split:
        data = CategoryChartData()
        data.categories = [m["mode"].upper() for m in split]
        data.add_series("Amount", [m["amount"] for m in split])
        gframe = slide.shapes.add_chart(
            XL_CHART_TYPE.PIE, Inches(1.8), Inches(1.4), Inches(6.4), Inches(5.4), data
        )
        chart = gframe.chart
        chart.has_legend = True
        chart.legend.position = XL_LEGEND_POSITION.RIGHT
        chart.legend.include_in_layout = False
        plot = chart.plots[0]
        plot.has_data_labels = True
        plot.data_labels.show_percentage = True
        plot.data_labels.show_value = False
        plot.data_labels.position = XL_LABEL_POSITION.OUTSIDE_END
        plot.data_labels.font.size = Pt(11)
    else:
        _add_title(slide, "", "No sales in this period.")

    # 5 — GST collected: CGST vs SGST, table by slab
    slide = _blank_slide(prs)
    _add_title(slide, "GST Collected",
               f"Total: Rs. {gst['total_tax']:,.2f}  (CGST Rs. {gst['total_cgst']:,.2f} + "
               f"SGST Rs. {gst['total_sgst']:,.2f})")
    rows = [
        [f"{s['gst_rate']:g}%", f"{s['taxable']:,.2f}", f"{s['cgst']:,.2f}",
         f"{s['sgst']:,.2f}", f"{s['total_tax']:,.2f}"]
        for s in gst["slabs"]
    ] or [["—", "0.00", "0.00", "0.00", "0.00"]]
    _add_table(slide, ["GST slab", "Taxable (Rs.)", "CGST (Rs.)", "SGST (Rs.)", "Total tax (Rs.)"],
               rows, top_in=1.7)

    # 6 — Stock health
    slide = _blank_slide(prs)
    _add_title(slide, "Stock Health", "Items at or below reorder level")
    rows = [
        [p["name"], f"{p['qty_on_hand']:g} {p['unit']}", f"{p['reorder_level']:g}"]
        for p in low_stock[:12]
    ] or [["All items above reorder level", "—", "—"]]
    _add_table(slide, ["Product", "On hand", "Reorder level"], rows)

    # 7 — Khata outstanding
    slide = _blank_slide(prs)
    _add_title(slide, "Khata Outstanding",
               f"Total credit outstanding: Rs. {khata['total_outstanding']:,.2f}")
    debtors = [c for c in khata["customers"] if c["balance"] > 0][:10]
    rows = [[c["name"], f"{c['balance']:,.2f}"] for c in debtors] or [["No credit outstanding", "0.00"]]
    _add_table(slide, ["Customer", "Balance (Rs.)"], rows, top_in=1.7)

    # 8 — Insights (agent-written, from the actual numbers)
    slide = _blank_slide(prs)
    _add_title(slide, "Insights")
    box = slide.shapes.add_textbox(Inches(0.7), Inches(1.6), Inches(8.6), Inches(5.2))
    tf = box.text_frame
    tf.word_wrap = True
    for i, insight in enumerate(insights[:6] or ["No insights supplied."]):
        p = tf.paragraphs[0] if i == 0 else tf.add_paragraph()
        p.text = f"• {insight}"
        p.font.size = Pt(16)
        p.space_after = Pt(14)

    prs.save(str(path))
    return str(path)
