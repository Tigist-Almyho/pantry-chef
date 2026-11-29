"""Pure helper functions for the UI: formatting, stock maths, expiry flags and
client-side validation.

No Streamlit and no HTTP in here, so everything can be unit-tested directly.
The limits mirror the backend's validation rules, so obviously invalid input is
rejected with a friendly message BEFORE any request is sent (the backend still
validates everything and its 422 responses are handled by the UI as well).
"""

from __future__ import annotations

from datetime import date
from typing import Any

EXPIRING_SOON_DAYS = 3

MAX_NAME = 100
MAX_CATEGORY = 50
MAX_UNIT = 30
MAX_INSTRUCTIONS = 5000


# --------------------------------------------------------------------------- #
# Formatting and stock maths
# --------------------------------------------------------------------------- #


def fmt(number: float) -> str:
    """12.0 -> '12', 0.30000000000000004 -> '0.3'."""
    return f"{number:g}"


def norm(name: str, unit: str) -> tuple[str, str]:
    """Same matching rule as the backend: trimmed, case-insensitive name + unit."""
    return (name.strip().casefold(), unit.strip().casefold())


def stock_totals(items: list[dict[str, Any]]) -> dict[tuple[str, str], dict[str, Any]]:
    """Total quantity per (name, unit), summed over duplicate inventory rows."""
    totals: dict[tuple[str, str], dict[str, Any]] = {}
    for item in items:
        entry = totals.setdefault(
            norm(item["name"], item["unit"]),
            {"name": item["name"], "unit": item["unit"], "quantity": 0.0},
        )
        entry["quantity"] += item["quantity"]
    return totals


# --------------------------------------------------------------------------- #
# Expiry flags
# --------------------------------------------------------------------------- #


def expiry_level(expiry: str | None, today: date) -> str:
    """'none' (no date), 'ok', 'soon' (within EXPIRING_SOON_DAYS) or 'expired'."""
    if not expiry:
        return "none"
    days = (date.fromisoformat(expiry) - today).days
    if days < 0:
        return "expired"
    if days <= EXPIRING_SOON_DAYS:
        return "soon"
    return "ok"


def expiry_label(expiry: str | None, today: date) -> str:
    """Text shown in the Status column of the pantry table."""
    level = expiry_level(expiry, today)
    if level == "none":
        return "-"
    days = (date.fromisoformat(expiry) - today).days
    if level == "expired":
        return f"🔴 Expired {-days}d ago"
    if level == "soon":
        return "🟠 Expires today" if days == 0 else f"🟠 Expires in {days}d"
    return "🟢 OK"


# --------------------------------------------------------------------------- #
# Client-side validation (each function returns a list of messages; empty = valid)
# --------------------------------------------------------------------------- #


def _text_errors(label: str, value: str, maximum: int) -> list[str]:
    value = value.strip()
    if not value:
        return [f"{label} is required."]
    if len(value) > maximum:
        return [f"{label} is too long (at most {maximum} characters)."]
    return []


def validate_item_fields(
    name: str,
    category: str,
    unit: str,
    quantity: float | None = None,
    *,
    positive: bool = False,
) -> list[str]:
    """Item / receipt line. ``positive=True`` requires quantity > 0 (receipt lines)."""
    errors = (
        _text_errors("Name", name, MAX_NAME)
        + _text_errors("Category", category, MAX_CATEGORY)
        + _text_errors("Unit", unit, MAX_UNIT)
    )
    if quantity is not None:
        if positive and quantity <= 0:
            errors.append("Quantity must be greater than 0.")
        elif not positive and quantity < 0:
            errors.append("Quantity cannot be negative.")
    return errors


def validate_ingredient(
    name: str, quantity: float, unit: str, existing: list[dict[str, Any]]
) -> list[str]:
    """One recipe ingredient; ``existing`` are the ingredients already added."""
    errors = (
        _text_errors("Ingredient name", name, MAX_NAME)
        + _text_errors("Ingredient unit", unit, MAX_UNIT)
    )
    if quantity <= 0:
        errors.append("Ingredient quantity must be greater than 0.")
    if name.strip() and unit.strip() and any(
        norm(line["name"], line["unit"]) == norm(name, unit) for line in existing
    ):
        errors.append("This ingredient (same name and unit) is already in the recipe.")
    return errors


def validate_recipe(name: str, instructions: str, ingredients: list[dict[str, Any]]) -> list[str]:
    errors = _text_errors("Recipe name", name, MAX_NAME)
    if len(instructions.strip()) > MAX_INSTRUCTIONS:
        errors.append(f"Instructions are too long (at most {MAX_INSTRUCTIONS} characters).")
    if not ingredients:
        errors.append("Add at least one ingredient.")
    return errors
