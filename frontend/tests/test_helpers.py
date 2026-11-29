"""Unit tests for helpers.py (formatting, stock maths, expiry flags, validation).

Pure functions: no backend and no Streamlit needed.
"""

from __future__ import annotations

from datetime import date

import pytest

from helpers import (
    MAX_CATEGORY,
    MAX_INSTRUCTIONS,
    MAX_NAME,
    MAX_UNIT,
    expiry_label,
    expiry_level,
    fmt,
    norm,
    stock_totals,
    validate_ingredient,
    validate_item_fields,
    validate_recipe,
)

TODAY = date(2030, 6, 15)


# ------------------------------ formatting -------------------------------- #


@pytest.mark.parametrize(
    "number, expected",
    [(12.0, "12"), (0.5, "0.5"), (0.1 + 0.2, "0.3"), (0, "0"), (1000.0, "1000")],
)
def test_fmt(number, expected):
    assert fmt(number) == expected


def test_norm_is_trimmed_and_case_insensitive():
    assert norm("  MILK ", "Liters") == norm("milk", " liters ")
    assert norm("Milk", "liters") != norm("Milk", "ml")


def test_stock_totals_sum_duplicate_rows_case_insensitively():
    items = [
        {"name": "Flour", "unit": "grams", "quantity": 100},
        {"name": "flour", "unit": "GRAMS", "quantity": 150},
        {"name": "Flour", "unit": "kg", "quantity": 2},
    ]
    totals = stock_totals(items)
    assert totals[norm("flour", "grams")]["quantity"] == 250
    assert totals[norm("flour", "kg")]["quantity"] == 2
    assert totals[norm("flour", "grams")]["name"] == "Flour"  # first spelling is kept


def test_stock_totals_of_empty_pantry_is_empty():
    assert stock_totals([]) == {}


# ------------------------------ expiry flags ------------------------------ #


@pytest.mark.parametrize(
    "expiry, level",
    [
        (None, "none"),
        ("", "none"),
        ("2030-06-14", "expired"),
        ("2000-01-01", "expired"),
        ("2030-06-15", "soon"),  # today
        ("2030-06-18", "soon"),  # exactly 3 days
        ("2030-06-19", "ok"),  # 4 days
        ("2031-01-01", "ok"),
    ],
)
def test_expiry_level(expiry, level):
    assert expiry_level(expiry, TODAY) == level


@pytest.mark.parametrize(
    "expiry, text",
    [
        (None, "-"),
        ("2030-06-12", "Expired 3d ago"),
        ("2030-06-15", "Expires today"),
        ("2030-06-17", "Expires in 2d"),
        ("2030-12-31", "OK"),
    ],
)
def test_expiry_label(expiry, text):
    assert text in expiry_label(expiry, TODAY)


# ----------------------------- item validation ----------------------------- #


def test_valid_item_has_no_errors():
    assert validate_item_fields("Milk", "dairy", "liters", 2) == []


def test_item_empty_and_blank_fields_are_reported():
    errors = validate_item_fields("", "   ", "")
    assert errors == ["Name is required.", "Category is required.", "Unit is required."]


def test_item_too_long_fields_are_reported():
    errors = validate_item_fields("x" * (MAX_NAME + 1), "y" * (MAX_CATEGORY + 1), "z" * (MAX_UNIT + 1))
    assert len(errors) == 3 and all("too long" in message for message in errors)


def test_item_limits_are_inclusive_and_whitespace_is_ignored():
    assert validate_item_fields(" " + "x" * MAX_NAME + " ", "c", "u") == []


def test_item_quantity_zero_is_allowed_for_inventory_but_not_for_receipt_lines():
    assert validate_item_fields("Milk", "dairy", "liters", 0) == []
    assert validate_item_fields("Milk", "dairy", "liters", 0, positive=True) == [
        "Quantity must be greater than 0."
    ]


def test_item_negative_quantity_is_rejected():
    assert validate_item_fields("Milk", "dairy", "liters", -1) == ["Quantity cannot be negative."]
    assert validate_item_fields("Milk", "dairy", "liters", -1, positive=True) == [
        "Quantity must be greater than 0."
    ]


# ------------------------- recipe / ingredient validation ------------------- #


def test_valid_ingredient_has_no_errors():
    assert validate_ingredient("Flour", 200, "grams", []) == []


def test_ingredient_errors():
    errors = validate_ingredient("", 0, "", [])
    assert "Ingredient name is required." in errors
    assert "Ingredient unit is required." in errors
    assert "Ingredient quantity must be greater than 0." in errors


def test_duplicate_ingredient_is_rejected_case_insensitively():
    existing = [{"name": "Flour", "quantity": 100, "unit": "grams"}]
    assert any("already in the recipe" in e for e in validate_ingredient(" flour ", 50, "GRAMS", existing))
    assert validate_ingredient("Flour", 50, "kg", existing) == []  # different unit is fine


def test_recipe_requires_a_name_and_at_least_one_ingredient():
    assert validate_recipe("", "", []) == ["Recipe name is required.", "Add at least one ingredient."]
    assert validate_recipe("Toast", "", [{"name": "Bread", "quantity": 1, "unit": "units"}]) == []


def test_recipe_instructions_length_limit():
    ingredients = [{"name": "Bread", "quantity": 1, "unit": "units"}]
    assert validate_recipe("Toast", "x" * MAX_INSTRUCTIONS, ingredients) == []
    assert any("too long" in e for e in validate_recipe("Toast", "x" * (MAX_INSTRUCTIONS + 1), ingredients))
