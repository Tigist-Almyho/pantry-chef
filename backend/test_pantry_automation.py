"""Tests for receipt scanning (bulk import) and recipes (suggestions + cooking).

These tests use the `client` / `session` fixtures from conftest.py
(in-memory SQLite). The recipes table starts empty in every test because the
startup seeding only runs with the real application lifespan.
"""

import pytest

from main import seed_recipes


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


def line(name="Milk", category="dairy", quantity=2, unit="liters", expiry_date=None):
    """One receipt line; the expiry_date key is omitted when not given."""
    data = {"name": name, "category": category, "quantity": quantity, "unit": unit}
    if expiry_date is not None:
        data["expiry_date"] = expiry_date
    return data


def scan(client, *lines):
    return client.post("/receipts/scan", json={"items": list(lines)})


def stock(client):
    """{(name, unit): quantity} for the whole inventory."""
    return {(i["name"], i["unit"]): i["quantity"] for i in client.get("/items").json()}


def make_recipe(**overrides):
    data = {
        "name": "Pancakes",
        "instructions": "Mix and fry.",
        "ingredients": [
            {"name": "Flour", "quantity": 200, "unit": "grams"},
            {"name": "Milk", "quantity": 0.3, "unit": "liters"},
            {"name": "Eggs", "quantity": 2, "unit": "units"},
        ],
    }
    data.update(overrides)
    return data


def create_recipe(client, **overrides):
    response = client.post("/recipes", json=make_recipe(**overrides))
    assert response.status_code == 201, response.text
    return response.json()


def stock_up(client):
    """Enough for one batch of the default recipe (and more)."""
    add_item(client, "Flour", 500, "grams", "dry")
    add_item(client, "Milk", 1, "liters", "dairy")
    add_item(client, "Eggs", 6, "units", "dairy")


def single(name, quantity, unit):
    return [{"name": name, "quantity": quantity, "unit": unit}]


# =========================================================================== #
# POST /receipts/scan
# =========================================================================== #


def test_scan_creates_new_items(client):
    response = scan(
        client,
        line("Milk", "dairy", 2, "liters", "2030-01-31"),
        line("Rice", "dry", 1.5, "kg"),
    )
    assert response.status_code == 200
    body = response.json()
    assert body["items_added"] == 2
    assert body["items_updated"] == 0
    assert body["updated"] == []
    assert [r["item"]["name"] for r in body["added"]] == ["Milk", "Rice"]

    first = body["added"][0]
    assert first["quantity_added"] == 2
    assert first["previous_quantity"] == 0
    assert first["item"]["id"] == 1
    assert first["item"]["category"] == "dairy"
    assert first["item"]["expiry_date"] == "2030-01-31"
    assert first["item"]["created_at"]

    assert len(client.get("/items").json()) == 2


def test_scan_new_items_are_persisted_and_readable(client):
    created = scan(client, line("Rice", "dry", 1.5, "kg")).json()["added"][0]["item"]
    fetched = client.get(f"/items/{created['id']}")
    assert fetched.status_code == 200
    assert fetched.json() == created


def test_scan_without_unit_defaults_to_units(client):
    payload = {"items": [{"name": "Eggs", "category": "dairy", "quantity": 12}]}
    response = client.post("/receipts/scan", json=payload)
    assert response.status_code == 200
    assert response.json()["added"][0]["item"]["unit"] == "units"


def test_scan_increments_existing_item(client):
    existing = add_item(client, "Milk", 2, "liters")
    response = scan(client, line("Milk", "dairy", 3, "liters"))
    assert response.status_code == 200
    body = response.json()
    assert (body["items_added"], body["items_updated"]) == (0, 1)
    assert body["added"] == []

    updated = body["updated"][0]
    assert updated["item"]["id"] == existing["id"]
    assert updated["quantity_added"] == 3
    assert updated["previous_quantity"] == 2
    assert updated["item"]["quantity"] == 5

    assert len(client.get("/items").json()) == 1  # no duplicate row
    assert client.get(f"/items/{existing['id']}").json()["quantity"] == 5


def test_scan_matches_name_and_unit_case_insensitively(client):
    existing = add_item(client, "Milk", 1, "liters")
    body = scan(client, line("  MILK ", "dairy", 1, "LITERS")).json()
    assert body["items_updated"] == 1
    assert body["items_added"] == 0
    assert client.get(f"/items/{existing['id']}").json()["quantity"] == 2


def test_scan_same_name_different_unit_creates_new_item(client):
    add_item(client, "Milk", 1, "liters")
    body = scan(client, line("Milk", "dairy", 500, "ml")).json()
    assert (body["items_added"], body["items_updated"]) == (1, 0)
    assert len(client.get("/items").json()) == 2


def test_scan_float_quantities_are_added_cleanly(client):
    add_item(client, "Butter", 0.1, "kg")
    body = scan(client, line("Butter", "dairy", 0.2, "kg")).json()
    assert body["updated"][0]["item"]["quantity"] == pytest.approx(0.3)


def test_scan_updates_expiry_date_when_provided(client):
    existing = add_item(client, "Milk", 2, "liters", expiry_date="2030-01-31")
    scan(client, line("Milk", "dairy", 1, "liters", "2031-02-01"))
    assert client.get(f"/items/{existing['id']}").json()["expiry_date"] == "2031-02-01"


def test_scan_sets_expiry_date_on_item_that_had_none(client):
    existing = add_item(client, "Milk", 2, "liters", expiry_date=None)
    scan(client, line("Milk", "dairy", 1, "liters", "2031-02-01"))
    assert client.get(f"/items/{existing['id']}").json()["expiry_date"] == "2031-02-01"


def test_scan_keeps_expiry_date_when_not_provided(client):
    existing = add_item(client, "Milk", 2, "liters", expiry_date="2030-01-31")
    scan(client, line("Milk", "dairy", 1, "liters"))
    assert client.get(f"/items/{existing['id']}").json()["expiry_date"] == "2030-01-31"


def test_scan_keeps_existing_category_on_upsert(client):
    existing = add_item(client, "Milk", 2, "liters", category="dairy")
    scan(client, line("Milk", "drinks", 1, "liters"))
    assert client.get(f"/items/{existing['id']}").json()["category"] == "dairy"


def test_scan_merges_duplicate_lines_within_one_receipt(client):
    response = scan(
        client,
        line("Eggs", "dairy", 6, "units"),
        line("eggs", "dairy", 6, "units", "2030-05-01"),
    )
    assert response.status_code == 200
    body = response.json()
    assert (body["items_added"], body["items_updated"]) == (1, 0)
    result = body["added"][0]
    assert result["quantity_added"] == 12
    assert result["previous_quantity"] == 0
    assert result["item"]["quantity"] == 12
    assert result["item"]["expiry_date"] == "2030-05-01"
    assert len(client.get("/items").json()) == 1


def test_scan_mixed_receipt_adds_and_updates(client):
    add_item(client, "Milk", 1, "liters")
    body = scan(
        client,
        line("Milk", "dairy", 2, "liters"),
        line("Bread", "bakery", 1, "units"),
        line("Rice", "dry", 2, "kg"),
    ).json()
    assert (body["items_added"], body["items_updated"]) == (2, 1)
    assert [r["item"]["name"] for r in body["added"]] == ["Bread", "Rice"]
    assert [r["item"]["name"] for r in body["updated"]] == ["Milk"]
    assert stock(client) == {
        ("Milk", "liters"): 3,
        ("Bread", "units"): 1,
        ("Rice", "kg"): 2,
    }


def test_scan_with_duplicate_inventory_rows_increments_the_first(client):
    first = add_item(client, "Milk", 1, "liters")
    second = add_item(client, "Milk", 1, "liters")
    scan(client, line("Milk", "dairy", 2, "liters"))
    assert client.get(f"/items/{first['id']}").json()["quantity"] == 3
    assert client.get(f"/items/{second['id']}").json()["quantity"] == 1


def test_scan_unicode_hebrew_items_accumulate(client):
    scan(client, line("חלב", "חלבי", 2, "ליטר"))
    body = scan(client, line("חלב", "חלבי", 2, "ליטר")).json()
    assert body["items_updated"] == 1
    assert body["updated"][0]["item"]["quantity"] == 4


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"items": []},
        {"items": "milk"},
        {"items": [line(quantity=0)]},
        {"items": [line(quantity=-2)]},
        {"items": [line(quantity="lots")]},
        {"items": [line(name="")]},
        {"items": [line(name="   ")]},
        {"items": [line(category="")]},
        {"items": [line(unit="")]},
        {"items": [line(expiry_date="31/01/2030")]},
        {"items": [{"category": "dairy", "quantity": 1, "unit": "liters"}]},
        {"items": [{"name": "Milk", "quantity": 1, "unit": "liters"}]},
        {"items": [{"name": "Milk", "category": "dairy", "unit": "liters"}]},
    ],
)
def test_scan_invalid_payload_returns_422(client, payload):
    assert client.post("/receipts/scan", json=payload).status_code == 422


def test_scan_too_many_lines_returns_422(client):
    payload = {"items": [line(name=f"Item {i}") for i in range(501)]}
    assert client.post("/receipts/scan", json=payload).status_code == 422


def test_scan_invalid_line_rejects_whole_receipt(client):
    add_item(client, "Milk", 1, "liters")
    response = scan(client, line("Milk", "dairy", 5, "liters"), line("Bad", quantity=-1))
    assert response.status_code == 422
    assert stock(client) == {("Milk", "liters"): 1}  # nothing applied


# =========================================================================== #
# GET /recipes and POST /recipes
# =========================================================================== #


def test_list_recipes_empty(client):
    response = client.get("/recipes")
    assert response.status_code == 200
    assert response.json() == []


def test_create_recipe_returns_201_with_ingredients(client):
    response = client.post("/recipes", json=make_recipe())
    assert response.status_code == 201
    body = response.json()
    assert body["id"] == 1
    assert body["name"] == "Pancakes"
    assert body["instructions"] == "Mix and fry."
    assert body["ingredients"] == [
        {"name": "Flour", "quantity": 200, "unit": "grams"},
        {"name": "Milk", "quantity": 0.3, "unit": "liters"},
        {"name": "Eggs", "quantity": 2, "unit": "units"},
    ]


def test_create_recipe_without_instructions_defaults_to_empty(client):
    payload = make_recipe()
    del payload["instructions"]
    response = client.post("/recipes", json=payload)
    assert response.status_code == 201
    assert response.json()["instructions"] == ""


def test_create_recipe_strips_whitespace(client):
    body = create_recipe(
        client, name="  Toast  ", ingredients=single("  Bread ", 2, " units ")
    )
    assert body["name"] == "Toast"
    assert body["ingredients"] == [{"name": "Bread", "quantity": 2, "unit": "units"}]


def test_list_recipes_returns_all_with_their_own_ingredients(client):
    create_recipe(client)
    create_recipe(client, name="Toast", ingredients=single("Bread", 2, "units"))
    response = client.get("/recipes")
    assert response.status_code == 200
    recipes = response.json()
    assert [r["name"] for r in recipes] == ["Pancakes", "Toast"]
    assert len(recipes[0]["ingredients"]) == 3
    assert recipes[1]["ingredients"] == [{"name": "Bread", "quantity": 2, "unit": "units"}]


def test_create_recipe_duplicate_name_returns_409(client):
    create_recipe(client)
    response = client.post("/recipes", json=make_recipe(name="  pancakes "))
    assert response.status_code == 409
    assert len(client.get("/recipes").json()) == 1


@pytest.mark.parametrize(
    "overrides",
    [
        {"name": ""},
        {"name": "   "},
        {"ingredients": []},
        {"ingredients": single("", 1, "units")},
        {"ingredients": single("Flour", 0, "grams")},
        {"ingredients": single("Flour", -5, "grams")},
        {"ingredients": single("Flour", "lots", "grams")},
        {"ingredients": single("Flour", 5, "")},
        {
            "ingredients": [
                {"name": "Flour", "quantity": 100, "unit": "grams"},
                {"name": "flour", "quantity": 50, "unit": "GRAMS"},
            ]
        },
        {"instructions": "x" * 5001},
    ],
)
def test_create_recipe_invalid_values_return_422(client, overrides):
    response = client.post("/recipes", json=make_recipe(**overrides))
    assert response.status_code == 422
    assert client.get("/recipes").json() == []


@pytest.mark.parametrize("missing", ["name", "ingredients"])
def test_create_recipe_missing_required_field_returns_422(client, missing):
    payload = make_recipe()
    del payload[missing]
    assert client.post("/recipes", json=payload).status_code == 422


def test_create_recipe_ingredient_missing_unit_returns_422(client):
    payload = make_recipe(ingredients=[{"name": "Flour", "quantity": 1}])
    assert client.post("/recipes", json=payload).status_code == 422


# ------------------------------ seed recipes ------------------------------ #


def test_seed_recipes_populates_empty_table(session, client):
    created = seed_recipes(session)
    assert created >= 3
    recipes = client.get("/recipes").json()
    assert len(recipes) == created
    for recipe in recipes:
        assert recipe["name"]
        assert recipe["instructions"]
        assert recipe["ingredients"]


def test_seed_recipes_is_idempotent(session, client):
    first = seed_recipes(session)
    assert seed_recipes(session) == 0
    assert len(client.get("/recipes").json()) == first


def test_seed_recipes_skips_when_recipes_already_exist(session, client):
    create_recipe(client)
    assert seed_recipes(session) == 0
    assert [r["name"] for r in client.get("/recipes").json()] == ["Pancakes"]


# =========================================================================== #
# GET /recipes/suggestions
# =========================================================================== #


def test_suggestions_empty_when_no_recipes(client):
    add_item(client)
    response = client.get("/recipes/suggestions")
    assert response.status_code == 200
    assert response.json() == []


def test_suggestions_with_empty_inventory_lists_everything_as_missing(client):
    create_recipe(client)
    response = client.get("/recipes/suggestions")
    assert response.status_code == 200
    [suggestion] = response.json()
    assert suggestion["name"] == "Pancakes"
    assert suggestion["can_cook"] is False
    assert len(suggestion["ingredients"]) == 3
    missing = {m["name"]: m for m in suggestion["missing_ingredients"]}
    assert set(missing) == {"Flour", "Milk", "Eggs"}
    assert missing["Flour"] == {
        "name": "Flour", "unit": "grams", "required": 200, "available": 0, "missing": 200,
    }


def test_suggestions_recipe_is_cookable_when_stock_is_sufficient(client):
    create_recipe(client)
    stock_up(client)
    [suggestion] = client.get("/recipes/suggestions").json()
    assert suggestion["can_cook"] is True
    assert suggestion["missing_ingredients"] == []


def test_suggestions_report_partial_shortage(client):
    create_recipe(client, ingredients=single("Eggs", 3, "units"))
    add_item(client, "Eggs", 1, "units")
    [suggestion] = client.get("/recipes/suggestions").json()
    assert suggestion["can_cook"] is False
    assert suggestion["missing_ingredients"] == [
        {"name": "Eggs", "unit": "units", "required": 3, "available": 1, "missing": 2}
    ]


def test_suggestions_exact_quantity_is_enough(client):
    create_recipe(client, ingredients=single("Eggs", 2, "units"))
    add_item(client, "Eggs", 2, "units")
    assert client.get("/recipes/suggestions").json()[0]["can_cook"] is True


def test_suggestions_unit_mismatch_counts_as_missing(client):
    create_recipe(client, ingredients=single("Flour", 200, "grams"))
    add_item(client, "Flour", 5, "kg")
    [suggestion] = client.get("/recipes/suggestions").json()
    assert suggestion["can_cook"] is False
    assert suggestion["missing_ingredients"][0]["available"] == 0


def test_suggestions_match_names_case_insensitively(client):
    create_recipe(client, ingredients=single("Flour", 200, "grams"))
    add_item(client, "  FLOUR ", 300, "Grams")
    assert client.get("/recipes/suggestions").json()[0]["can_cook"] is True


def test_suggestions_sum_quantities_across_inventory_rows(client):
    create_recipe(client, ingredients=single("Flour", 200, "grams"))
    add_item(client, "Flour", 100, "grams")
    add_item(client, "Flour", 150, "grams")
    assert client.get("/recipes/suggestions").json()[0]["can_cook"] is True


def test_suggestions_ignore_zero_quantity_items(client):
    create_recipe(client, ingredients=single("Eggs", 1, "units"))
    add_item(client, "Eggs", 0, "units")
    assert client.get("/recipes/suggestions").json()[0]["can_cook"] is False


def test_suggestions_cookable_recipes_come_first(client):
    create_recipe(client, name="Big Omelette", ingredients=single("Eggs", 10, "units"))
    create_recipe(client, name="Small Omelette", ingredients=single("Eggs", 2, "units"))
    add_item(client, "Eggs", 4, "units")
    suggestions = client.get("/recipes/suggestions").json()
    assert [s["name"] for s in suggestions] == ["Small Omelette", "Big Omelette"]
    assert [s["can_cook"] for s in suggestions] == [True, False]


def test_suggestions_only_cookable_filter(client):
    create_recipe(client, name="Big Omelette", ingredients=single("Eggs", 10, "units"))
    create_recipe(client, name="Small Omelette", ingredients=single("Eggs", 2, "units"))
    add_item(client, "Eggs", 4, "units")
    response = client.get("/recipes/suggestions", params={"only_cookable": "true"})
    assert response.status_code == 200
    assert [s["name"] for s in response.json()] == ["Small Omelette"]


def test_suggestions_only_cookable_returns_empty_list_when_nothing_cookable(client):
    create_recipe(client)
    response = client.get("/recipes/suggestions?only_cookable=true")
    assert response.status_code == 200
    assert response.json() == []


def test_suggestions_follow_receipt_scans(client):
    create_recipe(client)
    assert client.get("/recipes/suggestions").json()[0]["can_cook"] is False
    scan(
        client,
        line("Flour", "dry", 1, "kg"),  # wrong unit: still not cookable
        line("Milk", "dairy", 1, "liters"),
        line("Eggs", "dairy", 6, "units"),
    )
    assert client.get("/recipes/suggestions").json()[0]["can_cook"] is False
    scan(client, line("Flour", "dry", 500, "grams"))
    assert client.get("/recipes/suggestions").json()[0]["can_cook"] is True


# =========================================================================== #
# POST /recipes/{recipe_id}/cook
# =========================================================================== #


def test_cook_deducts_ingredients_and_returns_inventory(client):
    recipe = create_recipe(client)
    stock_up(client)
    response = client.post(f"/recipes/{recipe['id']}/cook")
    assert response.status_code == 200
    body = response.json()
    assert body["recipe_id"] == recipe["id"]
    assert body["recipe_name"] == "Pancakes"
    assert {(d["name"], d["unit"]): d["quantity"] for d in body["deducted"]} == {
        ("Flour", "grams"): 200,
        ("Milk", "liters"): 0.3,
        ("Eggs", "units"): 2,
    }

    inventory = {(i["name"], i["unit"]): i["quantity"] for i in body["inventory"]}
    assert inventory[("Flour", "grams")] == pytest.approx(300)
    assert inventory[("Milk", "liters")] == pytest.approx(0.7)
    assert inventory[("Eggs", "units")] == pytest.approx(4)
    assert stock(client) == inventory  # persisted


def test_cook_inventory_contains_untouched_items_too(client):
    recipe = create_recipe(client)
    stock_up(client)
    add_item(client, "Salt", 1, "kg", "spices")
    body = client.post(f"/recipes/{recipe['id']}/cook").json()
    assert len(body["inventory"]) == 4
    assert stock(client)[("Salt", "kg")] == 1


def test_cook_with_exact_quantity_leaves_zero_and_keeps_the_item(client):
    recipe = create_recipe(client, ingredients=single("Eggs", 2, "units"))
    item = add_item(client, "Eggs", 2, "units")
    assert client.post(f"/recipes/{recipe['id']}/cook").status_code == 200
    fetched = client.get(f"/items/{item['id']}")
    assert fetched.status_code == 200
    assert fetched.json()["quantity"] == 0


def test_cook_never_produces_negative_quantities(client):
    recipe = create_recipe(client)
    stock_up(client)
    for _ in range(10):
        client.post(f"/recipes/{recipe['id']}/cook")
    assert all(q >= 0 for q in stock(client).values())


def test_cook_matches_names_and_units_case_insensitively(client):
    recipe = create_recipe(client, ingredients=single("Flour", 200, "grams"))
    add_item(client, "flour", 500, "GRAMS")
    assert client.post(f"/recipes/{recipe['id']}/cook").status_code == 200
    assert stock(client)[("flour", "GRAMS")] == pytest.approx(300)


def test_cook_uses_earliest_expiry_first_across_inventory_rows(client):
    recipe = create_recipe(client, ingredients=single("Flour", 150, "grams"))
    later = add_item(client, "Flour", 100, "grams", expiry_date="2030-06-01")
    sooner = add_item(client, "Flour", 100, "grams", expiry_date="2030-01-01")
    no_expiry = add_item(client, "Flour", 100, "grams", expiry_date=None)

    assert client.post(f"/recipes/{recipe['id']}/cook").status_code == 200

    def qty(item):
        return client.get(f"/items/{item['id']}").json()["quantity"]

    assert qty(sooner) == 0
    assert qty(later) == 50
    assert qty(no_expiry) == 100  # items without an expiry date are used last


def test_cook_twice_until_stock_runs_out(client):
    recipe = create_recipe(client, ingredients=single("Eggs", 2, "units"))
    add_item(client, "Eggs", 5, "units")
    assert client.post(f"/recipes/{recipe['id']}/cook").status_code == 200
    assert client.post(f"/recipes/{recipe['id']}/cook").status_code == 200
    third = client.post(f"/recipes/{recipe['id']}/cook")
    assert third.status_code == 400
    assert stock(client)[("Eggs", "units")] == 1


def test_cook_insufficient_quantity_returns_400_with_details(client):
    recipe = create_recipe(client, ingredients=single("Eggs", 3, "units"))
    add_item(client, "Eggs", 1, "units")
    response = client.post(f"/recipes/{recipe['id']}/cook")
    assert response.status_code == 400
    detail = response.json()["detail"]
    assert detail["message"]
    assert detail["missing_ingredients"] == [
        {"name": "Eggs", "unit": "units", "required": 3, "available": 1, "missing": 2}
    ]


def test_cook_missing_ingredient_returns_400(client):
    recipe = create_recipe(client)
    add_item(client, "Flour", 500, "grams")
    add_item(client, "Eggs", 6, "units")  # no milk at all
    response = client.post(f"/recipes/{recipe['id']}/cook")
    assert response.status_code == 400
    missing = response.json()["detail"]["missing_ingredients"]
    assert [m["name"] for m in missing] == ["Milk"]
    assert missing[0]["available"] == 0
    assert missing[0]["missing"] == pytest.approx(0.3)


def test_cook_unit_mismatch_returns_400(client):
    recipe = create_recipe(client, ingredients=single("Flour", 200, "grams"))
    add_item(client, "Flour", 5, "kg")
    response = client.post(f"/recipes/{recipe['id']}/cook")
    assert response.status_code == 400
    assert response.json()["detail"]["missing_ingredients"][0]["unit"] == "grams"


def test_cook_failure_leaves_inventory_untouched(client):
    recipe = create_recipe(client)
    add_item(client, "Flour", 500, "grams")  # enough
    add_item(client, "Milk", 0.1, "liters")  # not enough
    add_item(client, "Eggs", 6, "units")  # enough
    before = stock(client)
    assert client.post(f"/recipes/{recipe['id']}/cook").status_code == 400
    assert stock(client) == before


def test_cook_with_empty_inventory_returns_400_listing_all_ingredients(client):
    recipe = create_recipe(client)
    response = client.post(f"/recipes/{recipe['id']}/cook")
    assert response.status_code == 400
    assert len(response.json()["detail"]["missing_ingredients"]) == 3


def test_cook_unknown_recipe_returns_404(client):
    response = client.post("/recipes/999/cook")
    assert response.status_code == 404
    assert response.json()["detail"] == "Recipe not found"


def test_cook_invalid_recipe_id_returns_422(client):
    assert client.post("/recipes/abc/cook").status_code == 422


def test_full_flow_scan_then_suggest_then_cook(client):
    recipe = create_recipe(client)
    scan(
        client,
        line("Flour", "dry", 500, "grams"),
        line("Milk", "dairy", 1, "liters", "2030-03-01"),
        line("Eggs", "dairy", 6, "units"),
    )
    [suggestion] = client.get("/recipes/suggestions").json()
    assert suggestion["can_cook"] is True

    assert client.post(f"/recipes/{recipe['id']}/cook").status_code == 200
    assert stock(client)[("Eggs", "units")] == 4

    scan(client, line("eggs", "dairy", 6, "units"))  # restock after shopping
    assert stock(client)[("Eggs", "units")] == 10
