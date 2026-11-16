"""Automated tests for PantryChef. Uses an in-memory SQLite DB only."""

from datetime import datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine

from main import app, get_session


@pytest.fixture(name="client")
def client_fixture():
    engine = create_engine(
        "sqlite://",  # in-memory database
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,  # share one connection so tables persist per test
    )
    SQLModel.metadata.create_all(engine)

    def override_get_session():
        with Session(engine) as session:
            yield session

    app.dependency_overrides[get_session] = override_get_session
    yield TestClient(app)
    app.dependency_overrides.clear()
    engine.dispose()


def make_item(**overrides):
    data = {
        "name": "Milk",
        "category": "dairy",
        "quantity": 2,
        "unit": "liters",
        "expiry_date": "2030-01-31",
    }
    data.update(overrides)
    return data


def create(client, **overrides):
    response = client.post("/items", json=make_item(**overrides))
    assert response.status_code == 201, response.text
    return response.json()


# ------------------------------- /health ---------------------------------- #


def test_health(client):
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


# ------------------------------ POST /items ------------------------------- #


def test_create_item_returns_201_and_all_fields(client):
    response = client.post("/items", json=make_item())
    assert response.status_code == 201
    body = response.json()
    assert body["id"] == 1
    assert body["name"] == "Milk"
    assert body["category"] == "dairy"
    assert body["quantity"] == 2
    assert body["unit"] == "liters"
    assert body["expiry_date"] == "2030-01-31"
    datetime.fromisoformat(body["created_at"])  # valid timestamp


def test_create_item_without_expiry_date(client):
    body = create(client, expiry_date=None)
    assert body["expiry_date"] is None


def test_create_item_omitting_expiry_and_unit_uses_defaults(client):
    response = client.post(
        "/items", json={"name": "Rice", "category": "dry", "quantity": 1}
    )
    assert response.status_code == 201
    body = response.json()
    assert body["expiry_date"] is None
    assert body["unit"] == "units"


def test_create_item_quantity_zero_is_allowed(client):
    assert create(client, quantity=0)["quantity"] == 0


def test_create_item_float_quantity(client):
    assert create(client, quantity=0.25)["quantity"] == 0.25


def test_create_item_strips_whitespace(client):
    body = create(client, name="  Cheese  ", category="  dairy ")
    assert body["name"] == "Cheese"
    assert body["category"] == "dairy"


def test_create_item_unicode_hebrew(client):
    body = create(client, name="חלב", category="חלבי", unit="ליטר")
    assert body["name"] == "חלב"
    assert client.get(f"/items/{body['id']}").json()["category"] == "חלבי"


def test_create_assigns_incrementing_ids(client):
    assert create(client, name="A")["id"] == 1
    assert create(client, name="B")["id"] == 2


@pytest.mark.parametrize(
    "overrides",
    [
        {"name": ""},
        {"name": "   "},
        {"category": ""},
        {"category": "   "},
        {"unit": ""},
        {"quantity": -1},
        {"quantity": -0.001},
        {"quantity": "lots"},
        {"expiry_date": "31-01-2030"},
        {"expiry_date": "not-a-date"},
        {"expiry_date": "2030-13-45"},
    ],
)
def test_create_item_invalid_values_return_422(client, overrides):
    response = client.post("/items", json=make_item(**overrides))
    assert response.status_code == 422


@pytest.mark.parametrize("missing", ["name", "category", "quantity"])
def test_create_item_missing_required_field_returns_422(client, missing):
    payload = make_item()
    del payload[missing]
    assert client.post("/items", json=payload).status_code == 422


def test_create_item_empty_body_returns_422(client):
    assert client.post("/items", json={}).status_code == 422


def test_create_item_invalid_does_not_persist(client):
    client.post("/items", json=make_item(quantity=-5))
    assert client.get("/items").json() == []


# ------------------------------- GET /items ------------------------------- #


def test_list_items_empty(client):
    response = client.get("/items")
    assert response.status_code == 200
    assert response.json() == []


def test_list_items_returns_all(client):
    create(client, name="Milk", category="dairy")
    create(client, name="Carrot", category="vegetables")
    response = client.get("/items")
    assert response.status_code == 200
    assert [i["name"] for i in response.json()] == ["Milk", "Carrot"]


def test_list_items_filter_by_category(client):
    create(client, name="Milk", category="dairy")
    create(client, name="Cheese", category="dairy")
    create(client, name="Carrot", category="vegetables")
    response = client.get("/items", params={"category": "dairy"})
    assert response.status_code == 200
    assert [i["name"] for i in response.json()] == ["Milk", "Cheese"]


def test_list_items_filter_is_case_insensitive(client):
    create(client, name="Milk", category="Dairy")
    response = client.get("/items?category=dAiRy")
    assert len(response.json()) == 1


def test_list_items_filter_hebrew_category(client):
    create(client, name="חלב", category="חלבי")
    create(client, name="גזר", category="ירקות")
    response = client.get("/items", params={"category": "חלבי"})
    assert [i["name"] for i in response.json()] == ["חלב"]


def test_list_items_filter_no_match_returns_empty_list(client):
    create(client, category="dairy")
    response = client.get("/items?category=spices")
    assert response.status_code == 200
    assert response.json() == []


# --------------------------- GET /items/{item_id} ------------------------- #


def test_get_item_by_id(client):
    created = create(client)
    response = client.get(f"/items/{created['id']}")
    assert response.status_code == 200
    assert response.json() == created


def test_get_item_not_found_returns_404(client):
    response = client.get("/items/999")
    assert response.status_code == 404
    assert response.json()["detail"] == "Item not found"


def test_get_item_invalid_id_returns_422(client):
    assert client.get("/items/abc").status_code == 422


# --------------------------- PUT /items/{item_id} ------------------------- #


def test_update_quantity_and_expiry_date(client):
    created = create(client)
    response = client.put(
        f"/items/{created['id']}",
        json={"quantity": 5.5, "expiry_date": "2031-06-15"},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["quantity"] == 5.5
    assert body["expiry_date"] == "2031-06-15"


def test_update_keeps_untouched_fields(client):
    created = create(client)
    body = client.put(f"/items/{created['id']}", json={"quantity": 9}).json()
    assert body["name"] == created["name"]
    assert body["category"] == created["category"]
    assert body["unit"] == created["unit"]
    assert body["expiry_date"] == created["expiry_date"]
    assert body["created_at"] == created["created_at"]
    assert body["id"] == created["id"]


def test_update_name_category_and_unit(client):
    created = create(client)
    body = client.put(
        f"/items/{created['id']}",
        json={"name": "Oat Milk", "category": "drinks", "unit": "ml"},
    ).json()
    assert (body["name"], body["category"], body["unit"]) == ("Oat Milk", "drinks", "ml")


def test_update_can_clear_expiry_date(client):
    created = create(client)
    body = client.put(f"/items/{created['id']}", json={"expiry_date": None}).json()
    assert body["expiry_date"] is None


def test_update_quantity_to_zero(client):
    created = create(client)
    assert client.put(f"/items/{created['id']}", json={"quantity": 0}).json()["quantity"] == 0


def test_update_persists(client):
    created = create(client)
    client.put(f"/items/{created['id']}", json={"quantity": 7})
    assert client.get(f"/items/{created['id']}").json()["quantity"] == 7


def test_update_empty_body_changes_nothing(client):
    created = create(client)
    response = client.put(f"/items/{created['id']}", json={})
    assert response.status_code == 200
    assert response.json() == created


def test_update_cannot_change_id(client):
    created = create(client)
    body = client.put(f"/items/{created['id']}", json={"id": 99, "quantity": 3}).json()
    assert body["id"] == created["id"]


def test_update_not_found_returns_404(client):
    response = client.put("/items/999", json={"quantity": 1})
    assert response.status_code == 404


@pytest.mark.parametrize(
    "payload",
    [
        {"quantity": -1},
        {"quantity": "many"},
        {"name": ""},
        {"name": None},
        {"category": "  "},
        {"quantity": None},
        {"expiry_date": "yesterday"},
    ],
)
def test_update_invalid_values_return_422(client, payload):
    created = create(client)
    response = client.put(f"/items/{created['id']}", json=payload)
    assert response.status_code == 422
    # the stored item must remain unchanged
    assert client.get(f"/items/{created['id']}").json() == created


def test_update_invalid_id_returns_422(client):
    assert client.put("/items/abc", json={"quantity": 1}).status_code == 422


# -------------------------- DELETE /items/{item_id} ----------------------- #


def test_delete_item(client):
    created = create(client)
    response = client.delete(f"/items/{created['id']}")
    assert response.status_code == 204
    assert response.content == b""
    assert client.get(f"/items/{created['id']}").status_code == 404


def test_delete_only_removes_target_item(client):
    first = create(client, name="A")
    second = create(client, name="B")
    client.delete(f"/items/{first['id']}")
    remaining = client.get("/items").json()
    assert [i["id"] for i in remaining] == [second["id"]]


def test_delete_not_found_returns_404(client):
    assert client.delete("/items/999").status_code == 404


def test_delete_twice_returns_404_second_time(client):
    created = create(client)
    assert client.delete(f"/items/{created['id']}").status_code == 204
    assert client.delete(f"/items/{created['id']}").status_code == 404


def test_delete_invalid_id_returns_422(client):
    assert client.delete("/items/abc").status_code == 422
