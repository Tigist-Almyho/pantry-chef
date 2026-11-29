"""Tests for manual reduction (POST /items/reduce).

Uses the `client` fixture from conftest.py (in-memory SQLite).
"""

import pytest


# ------------------------------- helpers ---------------------------------- #


def add_item(client, name="Milk", quantity=2, unit="liters", category="dairy",
             expiry_date=None):
    response = client.post(
        "/items",
        json={
            "name": name,
            "category": category,
            "quantity": quantity,
            "unit": unit,
            "expiry_date": expiry_date,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def reduce(client, *lines, reason=None):
    payload = {"items": list(lines)}
    if reason is not None:
        payload["reason"] = reason
    return client.post("/items/reduce", json=payload)


def line(name="Milk", quantity=1, unit="liters"):
    return {"name": name, "quantity": quantity, "unit": unit}


def qty(client, item):
    return client.get(f"/items/{item['id']}").json()["quantity"]


def stock(client):
    return {(i["name"], i["unit"]): i["quantity"] for i in client.get("/items").json()}


# ------------------------------- success ---------------------------------- #


def test_reduce_single_item(client):
    item = add_item(client, "Milk", 5, "liters")
    response = reduce(client, line("Milk", 2, "liters"))
    assert response.status_code == 200
    body = response.json()
    assert body["items_reduced"] == 1
    assert body["reason"] == "other"  # default
    [result] = body["results"]
    assert result["name"] == "Milk"
    assert result["unit"] == "liters"
    assert result["quantity_reduced"] == 2
    [adj] = result["adjustments"]
    assert adj["item_id"] == item["id"]
    assert adj["previous_quantity"] == 5
    assert adj["new_quantity"] == 3
    assert adj["quantity_removed"] == 2
    assert qty(client, item) == 3


def test_reduce_returns_full_updated_inventory(client):
    add_item(client, "Milk", 5, "liters")
    add_item(client, "Salt", 1, "kg", "spices")
    body = reduce(client, line("Milk", 1, "liters")).json()
    assert {(i["name"], i["unit"]): i["quantity"] for i in body["inventory"]} == {
        ("Milk", "liters"): 4,
        ("Salt", "kg"): 1,
    }


@pytest.mark.parametrize("reason", ["wasted", "expired", "removed", "other"])
def test_reduce_accepts_valid_reasons(client, reason):
    add_item(client, "Milk", 5, "liters")
    response = reduce(client, line(), reason=reason)
    assert response.status_code == 200
    assert response.json()["reason"] == reason


def test_reduce_to_exactly_zero_keeps_the_item(client):
    item = add_item(client, "Eggs", 3, "units")
    assert reduce(client, line("Eggs", 3, "units")).status_code == 200
    fetched = client.get(f"/items/{item['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["quantity"] == 0


def test_reduce_without_unit_defaults_to_units(client):
    item = add_item(client, "Eggs", 6, "units")
    response = client.post(
        "/items/reduce", json={"items": [{"name": "Eggs", "quantity": 2}]}
    )
    assert response.status_code == 200
    assert qty(client, item) == 4


def test_reduce_matches_name_and_unit_case_insensitively(client):
    item = add_item(client, "Milk", 5, "liters")
    assert reduce(client, line("  MILK ", 1, "LITERS")).status_code == 200
    assert qty(client, item) == 4


def test_reduce_float_quantities_are_clean(client):
    item = add_item(client, "Butter", 0.3, "kg")
    reduce(client, line("Butter", 0.1, "kg"))
    reduce(client, line("Butter", 0.1, "kg"))
    assert qty(client, item) == pytest.approx(0.1)


def test_reduce_unicode_hebrew(client):
    item = add_item(client, "חלב", 3, "ליטר", "חלבי")
    assert reduce(client, line("חלב", 1, "ליטר")).status_code == 200
    assert qty(client, item) == 2


def test_reduce_multiple_items_in_one_request(client):
    add_item(client, "Milk", 5, "liters")
    add_item(client, "Eggs", 6, "units")
    body = reduce(client, line("Milk", 1, "liters"), line("Eggs", 2, "units")).json()
    assert body["items_reduced"] == 2
    assert [r["name"] for r in body["results"]] == ["Milk", "Eggs"]
    assert stock(client) == {("Milk", "liters"): 4, ("Eggs", "units"): 4}


def test_reduce_merges_duplicate_lines(client):
    item = add_item(client, "Eggs", 6, "units")
    body = reduce(client, line("Eggs", 2, "units"), line("eggs", 3, "units")).json()
    assert body["items_reduced"] == 1
    assert body["results"][0]["quantity_reduced"] == 5
    assert qty(client, item) == 1


def test_reduce_only_touches_matching_unit(client):
    liters = add_item(client, "Milk", 5, "liters")
    ml = add_item(client, "Milk", 500, "ml")
    reduce(client, line("Milk", 1, "liters"))
    assert qty(client, liters) == 4
    assert qty(client, ml) == 500


# ------------------------------- FIFO ------------------------------------- #


def test_reduce_uses_earliest_expiry_first(client):
    later = add_item(client, "Flour", 100, "grams", expiry_date="2030-06-01")
    sooner = add_item(client, "Flour", 100, "grams", expiry_date="2030-01-01")
    no_expiry = add_item(client, "Flour", 100, "grams", expiry_date=None)

    body = reduce(client, line("Flour", 150, "grams")).json()

    assert qty(client, sooner) == 0
    assert qty(client, later) == 50
    assert qty(client, no_expiry) == 100  # rows without expiry are used last

    adjustments = body["results"][0]["adjustments"]
    assert [a["item_id"] for a in adjustments] == [sooner["id"], later["id"]]
    assert [a["quantity_removed"] for a in adjustments] == [100, 50]
    assert adjustments[0]["expiry_date"] == "2030-01-01"


def test_reduce_falls_back_to_rows_without_expiry(client):
    dated = add_item(client, "Flour", 100, "grams", expiry_date="2030-01-01")
    undated = add_item(client, "Flour", 100, "grams")
    reduce(client, line("Flour", 120, "grams"))
    assert qty(client, dated) == 0
    assert qty(client, undated) == 80


def test_reduce_ties_are_broken_by_id(client):
    first = add_item(client, "Flour", 100, "grams", expiry_date="2030-01-01")
    second = add_item(client, "Flour", 100, "grams", expiry_date="2030-01-01")
    reduce(client, line("Flour", 50, "grams"))
    assert qty(client, first) == 50
    assert qty(client, second) == 100


def test_reduce_skips_rows_that_are_already_zero(client):
    empty = add_item(client, "Flour", 0, "grams", expiry_date="2030-01-01")
    full = add_item(client, "Flour", 100, "grams", expiry_date="2030-06-01")
    body = reduce(client, line("Flour", 30, "grams")).json()
    assert qty(client, empty) == 0
    assert qty(client, full) == 70
    assert [a["item_id"] for a in body["results"][0]["adjustments"]] == [full["id"]]


def test_reduce_never_goes_negative(client):
    add_item(client, "Eggs", 3, "units")
    for _ in range(5):
        reduce(client, line("Eggs", 1, "units"))
    assert all(q >= 0 for q in stock(client).values())
    assert stock(client)[("Eggs", "units")] == 0


# ------------------------- insufficient stock (400) ----------------------- #


def test_reduce_more_than_available_returns_400_with_details(client):
    item = add_item(client, "Eggs", 2, "units")
    response = reduce(client, line("Eggs", 5, "units"))
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert detail["message"]
    assert detail["insufficient_items"] == [
        {"name": "Eggs", "unit": "units", "required": 5, "available": 2, "missing": 3}
    ]
    assert qty(client, item) == 2  # unchanged


def test_reduce_sums_stock_across_rows_before_deciding(client):
    add_item(client, "Flour", 100, "grams", expiry_date="2030-01-01")
    add_item(client, "Flour", 100, "grams", expiry_date="2030-06-01")
    assert reduce(client, line("Flour", 200, "grams")).status_code == 200
    assert reduce(client, line("Flour", 1, "grams")).status_code == 400


def test_reduce_unknown_item_returns_400_with_zero_available(client):
    response = reduce(client, line("Caviar", 1, "units"))
    assert response.status_code == 400
    [short] = response.json()["detail"]["insufficient_items"]
    assert short["available"] == 0
    assert short["missing"] == 1


def test_reduce_unit_mismatch_returns_400(client):
    add_item(client, "Flour", 5, "kg")
    response = reduce(client, line("Flour", 200, "grams"))
    assert response.status_code == 400
    assert response.json()["detail"]["insufficient_items"][0]["unit"] == "grams"


def test_reduce_duplicate_lines_are_summed_before_the_stock_check(client):
    add_item(client, "Eggs", 4, "units")
    response = reduce(client, line("Eggs", 3, "units"), line("eggs", 3, "units"))
    assert response.status_code == 400
    [short] = response.json()["detail"]["insufficient_items"]
    assert short["required"] == 6
    assert short["missing"] == 2


def test_reduce_is_atomic_when_one_line_is_short(client):
    add_item(client, "Milk", 5, "liters")
    add_item(client, "Eggs", 1, "units")
    before = stock(client)
    response = reduce(client, line("Milk", 2, "liters"), line("Eggs", 9, "units"))
    assert response.status_code == 400
    names = [m["name"] for m in response.json()["detail"]["insufficient_items"]]
    assert names == ["Eggs"]
    assert stock(client) == before  # Milk was not touched either


def test_reduce_reports_every_short_item(client):
    response = reduce(client, line("A", 1, "units"), line("B", 1, "units"))
    assert response.status_code == 400
    names = [m["name"] for m in response.json()["detail"]["insufficient_items"]]
    assert names == ["A", "B"]


# ----------------------------- validation (422) --------------------------- #


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"items": []},
        {"items": "milk"},
        {"items": [line(quantity=0)]},
        {"items": [line(quantity=-1)]},
        {"items": [line(quantity="lots")]},
        {"items": [line(name="")]},
        {"items": [line(name="   ")]},
        {"items": [line(unit="")]},
        {"items": [{"quantity": 1, "unit": "liters"}]},  # name missing
        {"items": [{"name": "Milk", "unit": "liters"}]},  # quantity missing
        {"reason": "because", "items": [line()]},
        {"reason": None, "items": [line()]},
    ],
)
def test_reduce_invalid_payload_returns_422(client, payload):
    add_item(client, "Milk", 5, "liters")
    assert client.post("/items/reduce", json=payload).status_code == 422
    assert stock(client) == {("Milk", "liters"): 5}


def test_reduce_too_many_lines_returns_422(client):
    payload = {"items": [line(name=f"Item {i}") for i in range(501)]}
    assert client.post("/items/reduce", json=payload).status_code == 422


def test_reduce_route_does_not_clash_with_item_routes(client):
    item = add_item(client, "Milk", 5, "liters")
    assert client.get(f"/items/{item['id']}").status_code == 200
    assert client.get("/items/reduce").status_code == 422  # GET /items/{id} with "reduce"


# --------------------------- both directions together --------------------- #


def test_reduce_after_receipt_scan_and_before_cooking(client):
    client.post(
        "/receipts/scan",
        json={"items": [{"name": "Eggs", "category": "dairy", "quantity": 6, "unit": "units"}]},
    )
    assert reduce(client, line("Eggs", 2, "units"), reason="expired").status_code == 200
    assert stock(client)[("Eggs", "units")] == 4

    recipe = client.post(
        "/recipes",
        json={
            "name": "Boiled Eggs",
            "instructions": "Boil.",
            "ingredients": [{"name": "Eggs", "quantity": 4, "unit": "units"}],
        },
    ).json()
    assert client.post(f"/recipes/{recipe['id']}/cook").status_code == 200
    assert stock(client)[("Eggs", "units")] == 0
    assert reduce(client, line("Eggs", 1, "units")).status_code == 400
