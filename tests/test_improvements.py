"""Regression + feature tests for the audit-driven improvements:
smarter tokenizer (brand letters kept), reorder velocity, khata aging."""

import pytest

from app.agent.skills import analytics, khata
from app.agent.skills.inventory import resolve_product
from tests.conftest import CHAT_ID, SHOP_ID, make_draft_with, seed_product
from app.agent.skills import billing

pytestmark = pytest.mark.asyncio


async def test_parle_g_resolves_in_the_real_catalog(db):
    """The audit's 'Parle G' concern: with the actual single Parle SKU it
    resolves cleanly (keeping the brand 'g' token only adds signal)."""
    await seed_product(db, "Parle-G 250g", mrp=20, cost=16, gst=18, qty=30, brand="Parle")
    r = await resolve_product(db, SHOP_ID, "Parle G")
    assert r["status"] == "resolved"
    assert r["product"]["name"] == "Parle-G 250g"


async def test_parle_g_still_offered_when_a_similar_parle_exists(db):
    """With two near-identical Parle products, asking is correct — but Parle-G
    must be among the offered candidates so the owner can pick it."""
    await seed_product(db, "Parle-G 250g", mrp=20, cost=16, gst=18, qty=30, brand="Parle")
    await seed_product(db, "Parle Rusk 200g", mrp=45, cost=38, gst=18, qty=10, brand="Parle")
    r = await resolve_product(db, SHOP_ID, "Parle G")
    assert r["status"] in ("resolved", "ambiguous")
    if r["status"] == "resolved":
        assert r["product"]["name"] == "Parle-G 250g"
    else:
        assert "Parle-G 250g" in {c["name"] for c in r["candidates"]}


async def test_reorder_recommendations_from_velocity(db):
    # Maggi: 50 in stock, sell 30 over the window → ~1/day → ~50 days left,
    # not flagged for a 7-day horizon. Butter: 6 in, sell 20 → runs out fast.
    await seed_product(db, "Maggi Noodles 70g", mrp=14, cost=12, gst=12, qty=50, reorder=10)
    await seed_product(db, "Amul Butter 100g", mrp=62, cost=50, gst=12, qty=6, reorder=6)
    for _ in range(5):
        d = await make_draft_with(db, [("Maggi Noodles 70g", 6)])
        await billing.finalize_bill(db, SHOP_ID, d, f"finalize:{d}")
    d = await make_draft_with(db, [("Amul Butter 100g", 4)])
    await billing.finalize_bill(db, SHOP_ID, d, f"finalize:{d}")

    rec = await analytics.get_reorder_recommendations(db, SHOP_ID, days_ahead=7)
    names = {r["name"] for r in rec["recommendations"]}
    # butter is at/below reorder level → flagged; suggested qty is positive
    assert "Amul Butter 100g" in names
    butter = next(r for r in rec["recommendations"] if r["name"] == "Amul Butter 100g")
    assert butter["suggested_order_qty"] > 0
    assert butter["daily_velocity"] > 0
    assert rec["est_total_reorder_cost"] >= butter["est_cost"] > 0


async def test_reorder_ignores_healthy_stock(db):
    await seed_product(db, "Tata Salt 1kg", mrp=28, cost=24, gst=0, qty=100, reorder=5)
    d = await make_draft_with(db, [("Tata Salt 1kg", 1)])
    await billing.finalize_bill(db, SHOP_ID, d, f"finalize:{d}")
    rec = await analytics.get_reorder_recommendations(db, SHOP_ID, days_ahead=7)
    assert all(r["name"] != "Tata Salt 1kg" for r in rec["recommendations"])


async def test_khata_aging_buckets_and_fifo(db):
    await khata.create_khata_customer(db, SHOP_ID, "Ramesh")
    await khata.charge_to_khata(db, SHOP_ID, "Ramesh", 500)
    await khata.record_khata_payment(db, SHOP_ID, "Ramesh", 200)
    aging = await khata.get_khata_aging(db, SHOP_ID, min_days=0)
    assert aging["total_outstanding"] == 300.0
    ramesh = next(c for c in aging["customers"] if c["customer_name"] == "Ramesh")
    assert ramesh["balance"] == 300.0
    assert ramesh["bucket"] == "0-15"          # charged just now
    assert ramesh["oldest_unsettled_days"] == 0


async def test_khata_aging_skips_settled_customers(db):
    await khata.create_khata_customer(db, SHOP_ID, "Priya")
    await khata.charge_to_khata(db, SHOP_ID, "Priya", 100)
    await khata.record_khata_payment(db, SHOP_ID, "Priya", 100)
    aging = await khata.get_khata_aging(db, SHOP_ID)
    assert all(c["customer_name"] != "Priya" for c in aging["customers"])


async def test_sales_summary_daily_series_still_correct(db):
    """The N-connection refactor must not change the per-day numbers."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    await seed_product(db, "Maggi Noodles 70g", mrp=14, cost=12, gst=12, qty=100)
    d = await make_draft_with(db, [("Maggi Noodles 70g", 6)])
    r = await billing.finalize_bill(db, SHOP_ID, d, f"finalize:{d}")
    # Query by the bill's SHOP-LOCAL date (created_at is UTC); analytics buckets
    # by local date, so slicing the UTC string would be off near the IST/UTC
    # midnight boundary.
    local_date = (datetime.fromisoformat(r["created_at"])
                  .astimezone(ZoneInfo("Asia/Kolkata")).date().isoformat())
    summary = await analytics.get_sales_summary(db, SHOP_ID, local_date, local_date)
    assert len(summary["daily_revenue"]) == 1
    assert summary["daily_revenue"][0]["bills"] == 1
    assert summary["daily_revenue"][0]["revenue"] == r["grand_total"]
