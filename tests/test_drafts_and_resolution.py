"""Checklist rows 2 & 10 at the tool layer: multi-turn draft editing, and
resolve_product returning ambiguous candidates instead of guessing."""

import pytest

from app.agent.errors import AmbiguousProductError, UnknownProductError
from app.agent.skills import billing
from app.agent.skills.inventory import resolve_product, resolve_product_strict
from tests.conftest import CHAT_ID, SHOP_ID, seed_product

pytestmark = pytest.mark.asyncio


async def _catalog(db):
    await seed_product(db, "Aashirvaad Atta 5kg", mrp=270, cost=230, gst=5,
                       qty=20, unit="packet", hsn="1101", brand="Aashirvaad")
    await seed_product(db, "Atta (loose)", mrp=38, cost=32, gst=0,
                       qty=100, unit="kg", hsn="1101", is_loose=True)
    await seed_product(db, "Maggi Noodles 70g", mrp=14, cost=12, gst=12,
                       qty=50, unit="packet", hsn="2104", brand="Nestle")
    await seed_product(db, "Amul Butter 100g", mrp=62, cost=50, gst=12,
                       qty=10, unit="piece", hsn="0405", brand="Amul")


async def test_ambiguous_atta_returns_candidates(db):
    """'atta' matches both SKUs → ambiguous result, agent must ask (row 10)."""
    await _catalog(db)
    result = await resolve_product(db, SHOP_ID, "atta")
    assert result["status"] == "ambiguous"
    names = {c["name"] for c in result["candidates"]}
    assert names == {"Aashirvaad Atta 5kg", "Atta (loose)"}


async def test_ambiguous_raises_typed_error_on_strict_path(db):
    await _catalog(db)
    with pytest.raises(AmbiguousProductError) as exc:
        await resolve_product_strict(db, SHOP_ID, "atta")
    assert len(exc.value.payload["candidates"]) == 2


async def test_unique_fuzzy_reference_resolves(db):
    await _catalog(db)
    for ref in ("maggi", "Maggi", "2 packets of maggi", "aashirvaad atta"):
        result = await resolve_product(db, SHOP_ID, ref)
        assert result["status"] == "resolved", f"{ref!r} → {result}"
    assert (await resolve_product(db, SHOP_ID, "maggi"))["product"]["name"] == "Maggi Noodles 70g"
    assert (await resolve_product(db, SHOP_ID, "aashirvaad atta"))["product"]["name"] == \
        "Aashirvaad Atta 5kg"


async def test_unknown_product_never_invented(db):
    await _catalog(db)
    result = await resolve_product(db, SHOP_ID, "surf excel")
    assert result["status"] == "not_found"
    with pytest.raises(UnknownProductError):
        await resolve_product_strict(db, SHOP_ID, "surf excel")


async def test_multi_turn_draft_edit_drop_butter_make_it_6_maggi(db):
    """Row 2: build a bill, then 'drop the butter, make it 6 Maggi'."""
    await _catalog(db)
    draft = await billing.start_draft_bill(db, SHOP_ID, CHAT_ID)
    draft_id = draft["draft_id"]
    await billing.add_item_to_draft(db, SHOP_ID, draft_id, "maggi", 4)
    await billing.add_item_to_draft(db, SHOP_ID, draft_id, "amul butter", 2)
    preview = await billing.view_draft_bill(db, SHOP_ID, draft_id)
    assert {(i["name"], i["qty"]) for i in preview["items"]} == {
        ("Maggi Noodles 70g", 4.0), ("Amul Butter 100g", 2.0),
    }

    # mid-build edit
    await billing.remove_item_from_draft(db, SHOP_ID, draft_id, "butter")
    preview = await billing.edit_item_in_draft(db, SHOP_ID, draft_id, "maggi", 6)
    assert [(i["name"], i["qty"]) for i in preview["items"]] == [("Maggi Noodles 70g", 6.0)]
    assert preview["totals"]["grand_total"] == 84.0

    result = await billing.finalize_bill(
        db, SHOP_ID, draft_id, f"finalize:{draft_id}", payment_mode="cash"
    )
    assert result["grand_total"] == 84.0
    assert result["items"][0]["qty"] == 6.0


async def test_adding_same_product_twice_merges_lines(db):
    await _catalog(db)
    draft = await billing.start_draft_bill(db, SHOP_ID, CHAT_ID)
    await billing.add_item_to_draft(db, SHOP_ID, draft["draft_id"], "maggi", 2)
    preview = await billing.add_item_to_draft(db, SHOP_ID, draft["draft_id"], "maggi", 3)
    assert len(preview["items"]) == 1
    assert preview["items"][0]["qty"] == 5.0


async def test_start_draft_resumes_existing_open_draft(db):
    await _catalog(db)
    first = await billing.start_draft_bill(db, SHOP_ID, CHAT_ID)
    await billing.add_item_to_draft(db, SHOP_ID, first["draft_id"], "maggi", 2)
    second = await billing.start_draft_bill(db, SHOP_ID, CHAT_ID)
    assert second["resumed_existing"] is True
    assert second["draft_id"] == first["draft_id"]
