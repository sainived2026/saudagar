"""Pure (sync) tests for the product-query tokenizer."""

from app.agent.skills.inventory import _query_tokens


def test_brand_letter_kept_when_not_after_number():
    # "G" in "Parle G" is a brand token, not grams — must survive
    assert _query_tokens("Parle G") == ["parle", "g"]


def test_unit_dropped_only_after_a_quantity():
    assert _query_tokens("2 packets of maggi") == ["maggi"]
    assert _query_tokens("500 g sugar") == ["sugar"]
    assert _query_tokens("1.5 kg atta") == ["atta"]


def test_attached_pack_size_survives():
    assert "5kg" in _query_tokens("aashirvaad atta 5kg")


def test_plain_query_unchanged():
    assert _query_tokens("surf excel") == ["surf", "excel"]
    assert _query_tokens("amul butter") == ["amul", "butter"]
