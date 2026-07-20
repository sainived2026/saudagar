"""§11 row 4 + §6.7 — khata ledger correctness and guardrails."""

import pytest

from app.agent.errors import OverpaymentError, UnknownKhataCustomerError, ValidationError
from app.agent.skills import billing, khata
from tests.conftest import SHOP_ID, make_draft_with, seed_product

pytestmark = pytest.mark.asyncio


async def test_charge_pay_balance_cycle(db):
    """Charge ₹500, pay ₹300, balance is ₹200 (checklist row 4)."""
    await khata.create_khata_customer(db, SHOP_ID, "Ramesh")
    charged = await khata.charge_to_khata(db, SHOP_ID, "Ramesh", 500, note="groceries")
    assert charged["balance"] == 500.0
    paid = await khata.record_khata_payment(db, SHOP_ID, "Ramesh", 300)
    assert paid["balance"] == 200.0
    balance = await khata.get_khata_balance(db, SHOP_ID, "Ramesh")
    assert balance["balance"] == 200.0
    assert len(balance["recent_entries"]) == 2


async def test_charge_unknown_customer_refused(db):
    """Never guess a customer into existence — offer to create instead (§6.7)."""
    with pytest.raises(UnknownKhataCustomerError):
        await khata.charge_to_khata(db, SHOP_ID, "Suresh", 100)
    with pytest.raises(UnknownKhataCustomerError):
        await khata.record_khata_payment(db, SHOP_ID, "Suresh", 100)
    with pytest.raises(UnknownKhataCustomerError):
        await khata.get_khata_balance(db, SHOP_ID, "Suresh")


async def test_customer_name_is_case_insensitive(db):
    await khata.create_khata_customer(db, SHOP_ID, "Ramesh")
    await khata.charge_to_khata(db, SHOP_ID, "ramesh", 50)
    balance = await khata.get_khata_balance(db, SHOP_ID, "RAMESH")
    assert balance["balance"] == 50.0
    assert balance["customer_name"] == "Ramesh"


async def test_overpayment_needs_explicit_confirmation(db):
    await khata.create_khata_customer(db, SHOP_ID, "Ramesh")
    await khata.charge_to_khata(db, SHOP_ID, "Ramesh", 100)
    with pytest.raises(OverpaymentError):
        await khata.record_khata_payment(db, SHOP_ID, "Ramesh", 500)
    # owner confirmed → advance recorded, balance goes negative
    result = await khata.record_khata_payment(db, SHOP_ID, "Ramesh", 500, allow_overpayment=True)
    assert result["balance"] == -400.0


async def test_amounts_must_be_positive(db):
    await khata.create_khata_customer(db, SHOP_ID, "Ramesh")
    with pytest.raises(ValidationError):
        await khata.charge_to_khata(db, SHOP_ID, "Ramesh", -10)
    with pytest.raises(ValidationError):
        await khata.record_khata_payment(db, SHOP_ID, "Ramesh", 0)


async def test_khata_bill_finalize_writes_ledger_in_same_transaction(db):
    """finalize with payment_mode='khata' charges the customer atomically."""
    await seed_product(db, "Maggi Noodles 70g", mrp=14, cost=12, gst=12, qty=50)
    await khata.create_khata_customer(db, SHOP_ID, "Ramesh")
    draft_id = await make_draft_with(db, [("Maggi Noodles 70g", 6)],
                                     customer="Ramesh", mode="khata")
    result = await billing.finalize_bill(db, SHOP_ID, draft_id, f"finalize:{draft_id}")
    assert result["charged_to_khata"] is True
    balance = await khata.get_khata_balance(db, SHOP_ID, "Ramesh")
    assert balance["balance"] == result["grand_total"]
    assert balance["recent_entries"][0]["ref_bill_id"] == result["bill_id"]


async def test_khata_finalize_refused_for_unknown_customer(db):
    await seed_product(db, "Maggi Noodles 70g", mrp=14, cost=12, gst=12, qty=50)
    draft_id = await make_draft_with(db, [("Maggi Noodles 70g", 1)],
                                     customer="Ghost", mode="khata")
    with pytest.raises(UnknownKhataCustomerError):
        await billing.finalize_bill(db, SHOP_ID, draft_id, f"finalize:{draft_id}")


async def test_list_customers_with_balances(db):
    await khata.create_khata_customer(db, SHOP_ID, "Ramesh")
    await khata.create_khata_customer(db, SHOP_ID, "Priya")
    await khata.charge_to_khata(db, SHOP_ID, "Ramesh", 300)
    await khata.charge_to_khata(db, SHOP_ID, "Priya", 700)
    await khata.record_khata_payment(db, SHOP_ID, "Priya", 200)
    listing = await khata.list_khata_customers_with_balance(db, SHOP_ID)
    assert listing["total_outstanding"] == 800.0
    assert listing["customers"][0] == {"name": "Priya", "balance": 500.0}
