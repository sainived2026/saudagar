"""Typed business-rule errors raised by tools (build prompt §4/§6.7).

Business rules live in the tools, enforced at the data layer. Each error
carries a structured payload so the agent can surface the problem
conversationally (e.g. every short line of an oversell at once).
"""

from __future__ import annotations

from typing import Any


class SaudagarError(Exception):
    """Base for all business-rule violations. `payload` is JSON-serializable."""

    def __init__(self, message: str, payload: dict[str, Any] | None = None):
        super().__init__(message)
        self.message = message
        self.payload = payload or {}

    def to_dict(self) -> dict[str, Any]:
        return {"error": type(self).__name__, "message": self.message, **self.payload}


class OversellError(SaudagarError):
    """Finalize refused: at least one line exceeds current stock.

    payload["shortfalls"] lists EVERY short item (product, requested,
    available) so the owner can fix the whole bill in one message.
    """


class BelowCostError(SaudagarError):
    """Selling below cost refused (ex-GST unit price vs ex-GST cost_price)."""


class UnknownProductError(SaudagarError):
    """No product matches the reference; the catalog is the source of truth."""


class AmbiguousProductError(SaudagarError):
    """Multiple products match; payload["candidates"] lists them so the agent
    can ask the owner which one — never guess."""


class UnknownKhataCustomerError(SaudagarError):
    """Khata charge/payment refused: customer doesn't exist. Offer to create."""


class OverpaymentError(SaudagarError):
    """Khata payment would push the balance negative; agent must confirm
    (retry with allow_overpayment=True) rather than silently clamping."""


class DraftNotFoundError(SaudagarError):
    """No open draft bill with that id (missing, finalized, or cancelled)."""


class EmptyDraftError(SaudagarError):
    """Finalize refused: the draft has no items."""


class MissingPaymentModeError(SaudagarError):
    """Finalize refused: no payment mode on the draft and none supplied."""


class ValidationError(SaudagarError):
    """Bad tool input (negative qty, unknown unit, bad payment mode, ...)."""
