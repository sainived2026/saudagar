"""§6.3 — GST correctness with known input→output pairs.

MRP is GST-inclusive. taxable = round(total/(1+r/100), 2) ROUND_HALF_UP;
tax = total - taxable; cgst = round(tax/2, 2); sgst = tax - cgst (remainder,
so cgst+sgst == tax EXACTLY); explicit round_off lands grand_total on a rupee.
"""

from decimal import Decimal

import pytest

from app.agent.skills.billing import compute_bill_totals, compute_line_item

D = Decimal


def line(qty, mrp, rate):
    return compute_line_item(D(qty), D(mrp), D(rate))


class TestLineItem:
    def test_maggi_18pct(self):
        # 6 x ₹14 = ₹84.00 inc-GST @18% → taxable 84/1.18 = 71.1864… → 71.19
        calc = line("6", "14", "18")
        assert calc["line_total"] == D("84.00")
        assert calc["taxable_value"] == D("71.19")
        assert calc["tax_amount"] == D("12.81")
        assert calc["cgst"] == D("6.41")   # round(6.405) half-up
        assert calc["sgst"] == D("6.40")   # remainder — NOT symmetric
        assert calc["cgst"] + calc["sgst"] == calc["tax_amount"]

    def test_zero_slab_skips_tax_entirely(self):
        # loose atta @0% — taxable == line total, no tax at all
        calc = line("2.5", "36", "0")
        assert calc["line_total"] == D("90.00")
        assert calc["taxable_value"] == D("90.00")
        assert calc["cgst"] == calc["sgst"] == D("0.00")

    def test_5pct_slab(self):
        # 1 x ₹52.50 @5% → taxable 50.00, tax 2.50, cgst 1.25, sgst 1.25
        calc = line("1", "52.50", "5")
        assert calc["taxable_value"] == D("50.00")
        assert calc["cgst"] == D("1.25")
        assert calc["sgst"] == D("1.25")

    def test_12pct_slab_half_up_rounding(self):
        # 3 x ₹10 @12% → 30.00 → taxable 26.785714 → 26.79 (half-up), tax 3.21
        calc = line("3", "10", "12")
        assert calc["taxable_value"] == D("26.79")
        assert calc["tax_amount"] == D("3.21")
        assert calc["cgst"] == D("1.61")   # 1.605 rounds half-up
        assert calc["sgst"] == D("1.60")
        assert calc["cgst"] + calc["sgst"] == D("3.21")

    def test_fractional_qty_loose_goods(self):
        # 1.25 kg x ₹42/kg @5% → 52.50 → taxable 50.00
        calc = line("1.25", "42", "5")
        assert calc["line_total"] == D("52.50")
        assert calc["taxable_value"] == D("50.00")

    @pytest.mark.parametrize("qty,mrp,rate", [
        ("1", "9.99", "18"), ("7", "13", "12"), ("2", "55.55", "5"),
        ("11", "3", "18"), ("0.75", "108", "5"),
    ])
    def test_invariants_hold_for_any_line(self, qty, mrp, rate):
        calc = line(qty, mrp, rate)
        # tax split is exact, never off by a paisa
        assert calc["cgst"] + calc["sgst"] == calc["tax_amount"]
        # taxable + tax reconstructs the inclusive total exactly
        assert calc["taxable_value"] + calc["tax_amount"] == calc["line_total"]


class TestBillTotals:
    def test_round_off_lands_on_whole_rupee(self):
        lines = [line("6", "14", "18"), line("1", "52.50", "5")]
        totals = compute_bill_totals(lines)
        # 84.00 + 52.50 = 136.50 → rounds half-up to 137, round_off +0.50
        assert totals["raw_total"] == D("136.50")
        assert totals["grand_total"] == D("137")
        assert totals["round_off"] == D("0.50")

    def test_negative_round_off(self):
        lines = [line("1", "10.49", "0")]
        totals = compute_bill_totals(lines)
        assert totals["grand_total"] == D("10")
        assert totals["round_off"] == D("-0.49")

    def test_no_round_off_when_exact(self):
        totals = compute_bill_totals([line("6", "14", "18")])  # 84.00
        assert totals["round_off"] == D("0.00")
        assert totals["grand_total"] == D("84")

    def test_totals_are_sums_of_lines(self):
        lines = [line("6", "14", "18"), line("2.5", "36", "0"), line("1", "52.50", "5")]
        totals = compute_bill_totals(lines)
        assert totals["subtotal_taxable"] == sum(l["taxable_value"] for l in lines)
        assert totals["total_cgst"] == sum(l["cgst"] for l in lines)
        assert totals["total_sgst"] == sum(l["sgst"] for l in lines)
        assert (totals["subtotal_taxable"] + totals["total_cgst"] + totals["total_sgst"]
                + totals["round_off"]) == totals["grand_total"]
