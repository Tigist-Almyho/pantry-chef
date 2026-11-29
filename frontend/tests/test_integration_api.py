"""Integration tests: api_client.py against the REAL backend over HTTP.

The `api` fixture (conftest.py) starts the backend on a temporary database and
empties the pantry before each test. The backend seeds four sample recipes on
startup (Pancakes, Cheese Omelette, ...), which these tests rely on.
"""

from __future__ import annotations

import uuid

import pytest

from api_client import ApiError


def stock(api) -> dict[tuple[str, str], float]:
    return {(i["name"], i["unit"]): i["quantity"] for i in api.list_items()}


def recipe_named(api, name: str) -> dict:
    return next(r for r in api.list_recipes() if r["name"] == name)


def unique(prefix: str) -> str:
    return f"{prefix} {uuid.uuid4().hex[:8]}"


def test_health(api):
    assert api.health() == {"status": "ok"}


# --------------------------------- items ---------------------------------- #


def test_item_crud_round_trip(api):
    created = api.create_item("Milk", "dairy", 2, "liters", "2030-01-31")
    assert created["id"] and created["expiry_date"] == "2030-01-31"

    assert api.get_item(created["id"]) == created
    updated = api.update_item(created["id"], {"quantity": 5.5, "expiry_date": None})
    assert updated["quantity"] == 5.5 and updated["expiry_date"] is None

    api.delete_item(created["id"])
    assert api.list_items() == []
    with pytest.raises(ApiError) as caught:
        api.get_item(created["id"])
    assert caught.value.status_code == 404


def test_category_filter_uses_the_backend(api):
    api.create_item("Milk", "dairy", 1, "liters")
    api.create_item("Carrot", "vegetables", 3, "units")
    assert [i["name"] for i in api.list_items(category="dairy")] == ["Milk"]
    assert api.list_items(category="spices") == []


def test_create_item_with_negative_quantity_is_a_422(api):
    with pytest.raises(ApiError) as caught:
        api.create_item("Milk", "dairy", -1)
    assert caught.value.status_code == 422
    assert any("quantity" in line for line in caught.value.field_errors)


def test_update_and_delete_unknown_item_are_404(api):
    for call in (lambda: api.update_item(9999, {"quantity": 1}), lambda: api.delete_item(9999)):
        with pytest.raises(ApiError) as caught:
            call()
        assert caught.value.status_code == 404


# ------------------------------ receipt scan ------------------------------- #


def test_scan_receipt_adds_then_merges(api):
    first = api.scan_receipt([{"name": "Eggs", "category": "dairy", "quantity": 6, "unit": "units"}])
    assert (first["items_added"], first["items_updated"]) == (1, 0)

    second = api.scan_receipt([{"name": "eggs", "category": "dairy", "quantity": 6, "unit": "UNITS"}])
    assert (second["items_added"], second["items_updated"]) == (0, 1)
    assert second["updated"][0]["previous_quantity"] == 6
    assert stock(api) == {("Eggs", "units"): 12}


def test_scan_receipt_with_invalid_line_is_a_422_and_changes_nothing(api):
    with pytest.raises(ApiError) as caught:
        api.scan_receipt([{"name": "Milk", "category": "dairy", "quantity": 0, "unit": "liters"}])
    assert caught.value.status_code == 422
    assert api.list_items() == []


# --------------------------------- reduce ---------------------------------- #


def test_reduce_is_fifo_by_expiry_date(api):
    later = api.create_item("Flour", "dry", 100, "grams", "2030-06-01")
    sooner = api.create_item("Flour", "dry", 100, "grams", "2030-01-01")

    result = api.reduce_items([{"name": "Flour", "quantity": 150, "unit": "grams"}], reason="wasted")

    assert result["reason"] == "wasted"
    adjustments = result["results"][0]["adjustments"]
    assert [a["item_id"] for a in adjustments] == [sooner["id"], later["id"]]
    assert api.get_item(sooner["id"])["quantity"] == 0
    assert api.get_item(later["id"])["quantity"] == 50


def test_reduce_insufficient_stock_is_a_400_with_rows(api):
    item = api.create_item("Eggs", "dairy", 2, "units")
    with pytest.raises(ApiError) as caught:
        api.reduce_items([{"name": "Eggs", "quantity": 5, "unit": "units"}])
    error = caught.value
    assert error.status_code == 400
    assert error.rows == [{"name": "Eggs", "unit": "units", "required": 5, "available": 2, "missing": 3}]
    assert api.get_item(item["id"])["quantity"] == 2  # unchanged


# --------------------------- recipes and cooking --------------------------- #


def test_seeded_recipes_are_available(api):
    names = {r["name"] for r in api.list_recipes()}
    assert {"Pancakes", "Cheese Omelette"} <= names


def test_create_recipe_and_duplicate_name_is_409(api):
    name = unique("Toast")
    created = api.create_recipe(name, [{"name": "Bread", "quantity": 2, "unit": "units"}], "Toast it.")
    assert created["name"] == name
    with pytest.raises(ApiError) as caught:
        api.create_recipe(name, [{"name": "Bread", "quantity": 1, "unit": "units"}])
    assert caught.value.status_code == 409


def test_scan_suggest_cook_flow(api):
    omelette = recipe_named(api, "Cheese Omelette")  # 3 eggs + 50 g cheese

    before = next(r for r in api.suggestions() if r["id"] == omelette["id"])
    assert before["can_cook"] is False
    assert {m["name"] for m in before["missing_ingredients"]} == {"Eggs", "Cheese"}
    assert omelette["id"] not in [r["id"] for r in api.suggestions(only_cookable=True)]

    api.scan_receipt(
        [
            {"name": "Eggs", "category": "dairy", "quantity": 6, "unit": "units"},
            {"name": "Cheese", "category": "dairy", "quantity": 100, "unit": "grams"},
        ]
    )
    assert omelette["id"] in [r["id"] for r in api.suggestions(only_cookable=True)]

    result = api.cook_recipe(omelette["id"])
    assert result["recipe_name"] == "Cheese Omelette"
    assert stock(api) == {("Eggs", "units"): 3, ("Cheese", "grams"): 50}
    assert {(i["name"], i["quantity"]) for i in result["inventory"]} == {("Eggs", 3), ("Cheese", 50)}


def test_cook_with_missing_ingredients_is_a_400_and_changes_nothing(api):
    omelette = recipe_named(api, "Cheese Omelette")
    api.create_item("Eggs", "dairy", 1, "units")
    with pytest.raises(ApiError) as caught:
        api.cook_recipe(omelette["id"])
    error = caught.value
    assert error.status_code == 400
    assert {row["name"] for row in error.rows} == {"Eggs", "Cheese"}
    assert stock(api) == {("Eggs", "units"): 1}


def test_cook_unknown_recipe_is_a_404(api):
    with pytest.raises(ApiError) as caught:
        api.cook_recipe(99999)
    assert caught.value.status_code == 404
