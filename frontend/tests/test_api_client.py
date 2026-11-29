"""Unit tests for api_client.py. No backend needed: HTTP is faked with httpx.MockTransport."""

from __future__ import annotations

import json
from datetime import date

import httpx
import pytest

from api_client import DEFAULT_BACKEND_URL, ApiError, PantryClient, get_backend_url


def make_client(handler) -> tuple[PantryClient, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def recording(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return handler(request)

    client = PantryClient("http://test", transport=httpx.MockTransport(recording))
    return client, seen


def body(request: httpx.Request):
    return json.loads(request.content)


# ------------------------------ configuration ----------------------------- #


def test_backend_url_defaults_when_unset(monkeypatch):
    monkeypatch.delenv("BACKEND_URL", raising=False)
    assert get_backend_url() == DEFAULT_BACKEND_URL == "http://127.0.0.1:8000"


def test_backend_url_defaults_when_blank(monkeypatch):
    monkeypatch.setenv("BACKEND_URL", "   ")
    assert get_backend_url() == DEFAULT_BACKEND_URL


def test_backend_url_from_env_without_trailing_slash(monkeypatch):
    monkeypatch.setenv("BACKEND_URL", "http://example.com:9000/")
    assert get_backend_url() == "http://example.com:9000"
    assert PantryClient().base_url == "http://example.com:9000"


# ------------------------------ requests sent ----------------------------- #


def test_health():
    client, seen = make_client(lambda r: httpx.Response(200, json={"status": "ok"}))
    assert client.health() == {"status": "ok"}
    assert seen[0].method == "GET" and seen[0].url.path == "/health"


def test_list_items_without_category_sends_no_filter():
    client, seen = make_client(lambda r: httpx.Response(200, json=[]))
    assert client.list_items() == []
    assert "category" not in seen[0].url.params


def test_list_items_with_category_sends_query_param():
    client, seen = make_client(lambda r: httpx.Response(200, json=[]))
    client.list_items(category="dairy")
    assert seen[0].url.params["category"] == "dairy"


def test_create_item_payload_serialises_dates():
    client, seen = make_client(lambda r: httpx.Response(201, json={"id": 1}))
    client.create_item("Milk", "dairy", 2, "liters", date(2030, 1, 31))
    assert seen[0].method == "POST" and seen[0].url.path == "/items"
    assert body(seen[0]) == {
        "name": "Milk",
        "category": "dairy",
        "quantity": 2,
        "unit": "liters",
        "expiry_date": "2030-01-31",
    }


def test_update_item_uses_put_and_can_clear_the_expiry_date():
    client, seen = make_client(lambda r: httpx.Response(200, json={"id": 7}))
    client.update_item(7, {"quantity": 3, "expiry_date": None})
    assert seen[0].method == "PUT" and seen[0].url.path == "/items/7"
    assert body(seen[0]) == {"quantity": 3, "expiry_date": None}


def test_delete_item_returns_none_on_204():
    client, seen = make_client(lambda r: httpx.Response(204))
    assert client.delete_item(7) is None
    assert seen[0].method == "DELETE" and seen[0].url.path == "/items/7"


def test_scan_receipt_payload():
    client, seen = make_client(lambda r: httpx.Response(200, json={"items_added": 1}))
    line = {"name": "Milk", "category": "dairy", "quantity": 2, "unit": "liters", "expiry_date": date(2030, 1, 31)}
    client.scan_receipt([line])
    assert seen[0].url.path == "/receipts/scan"
    assert body(seen[0]) == {"items": [{**line, "expiry_date": "2030-01-31"}]}


def test_reduce_items_payload_includes_reason():
    client, seen = make_client(lambda r: httpx.Response(200, json={}))
    client.reduce_items([{"name": "Milk", "quantity": 1, "unit": "liters"}], reason="expired")
    assert seen[0].url.path == "/items/reduce"
    assert body(seen[0]) == {
        "reason": "expired",
        "items": [{"name": "Milk", "quantity": 1, "unit": "liters"}],
    }


def test_reduce_items_default_reason_is_other():
    client, seen = make_client(lambda r: httpx.Response(200, json={}))
    client.reduce_items([{"name": "Milk", "quantity": 1}])
    assert body(seen[0])["reason"] == "other"


@pytest.mark.parametrize("flag, expected", [(True, "true"), (False, "false")])
def test_suggestions_only_cookable_flag(flag, expected):
    client, seen = make_client(lambda r: httpx.Response(200, json=[]))
    client.suggestions(only_cookable=flag)
    assert seen[0].url.path == "/recipes/suggestions"
    assert seen[0].url.params["only_cookable"] == expected


def test_create_recipe_payload():
    client, seen = make_client(lambda r: httpx.Response(201, json={"id": 1}))
    client.create_recipe("Toast", [{"name": "Bread", "quantity": 2, "unit": "units"}], "Toast it.")
    assert seen[0].url.path == "/recipes"
    assert body(seen[0]) == {
        "name": "Toast",
        "instructions": "Toast it.",
        "ingredients": [{"name": "Bread", "quantity": 2, "unit": "units"}],
    }


def test_cook_recipe_uses_post_to_the_cook_path():
    client, seen = make_client(lambda r: httpx.Response(200, json={"recipe_id": 3}))
    assert client.cook_recipe(3) == {"recipe_id": 3}
    assert seen[0].method == "POST" and seen[0].url.path == "/recipes/3/cook"


# ------------------------------- API errors ------------------------------- #


def error_for(status: int, payload) -> ApiError:
    client, _ = make_client(lambda r: httpx.Response(status, json=payload))
    with pytest.raises(ApiError) as caught:
        client.list_items()
    return caught.value


def test_400_insufficient_items_are_exposed_as_rows():
    detail = {
        "message": "Not enough stock to reduce these items",
        "insufficient_items": [
            {"name": "Eggs", "unit": "units", "required": 5, "available": 2, "missing": 3}
        ],
    }
    error = error_for(400, {"detail": detail})
    assert error.status_code == 400
    assert error.message == "Not enough stock to reduce these items"
    assert error.rows == detail["insufficient_items"]
    assert not error.is_connection_error


def test_400_missing_ingredients_are_exposed_as_rows():
    detail = {
        "message": "Not enough ingredients to cook this recipe",
        "missing_ingredients": [
            {"name": "Milk", "unit": "liters", "required": 0.3, "available": 0, "missing": 0.3}
        ],
    }
    error = error_for(400, {"detail": detail})
    assert error.rows[0]["name"] == "Milk"


def test_404_message_is_the_backend_detail():
    error = error_for(404, {"detail": "Item not found"})
    assert (error.status_code, error.message, error.rows) == (404, "Item not found", [])


def test_409_message_is_the_backend_detail():
    error = error_for(409, {"detail": "Recipe name already exists"})
    assert (error.status_code, error.message) == (409, "Recipe name already exists")


def test_422_validation_errors_are_readable():
    detail = [
        {"loc": ["body", "items", 0, "quantity"], "msg": "Input should be greater than 0", "type": "greater_than"},
        {"loc": ["body", "name"], "msg": "Field required", "type": "missing"},
    ]
    error = error_for(422, {"detail": detail})
    assert error.status_code == 422
    assert error.field_errors == [
        "items.0.quantity: Input should be greater than 0",
        "name: Field required",
    ]
    assert "quantity: Input should be greater than 0" in error.message


def test_error_without_json_body_still_reports_the_status():
    client, _ = make_client(lambda r: httpx.Response(500, text="Internal Server Error"))
    with pytest.raises(ApiError) as caught:
        client.health()
    assert caught.value.status_code == 500
    assert "500" in caught.value.message


def test_success_with_invalid_json_is_an_error():
    client, _ = make_client(lambda r: httpx.Response(200, text="<html>not json</html>"))
    with pytest.raises(ApiError) as caught:
        client.health()
    assert "not valid JSON" in caught.value.message


# ----------------------------- network failures --------------------------- #


def test_unreachable_backend_is_a_connection_error():
    def refuse(request):
        raise httpx.ConnectError("connection refused")

    client, _ = make_client(refuse)
    with pytest.raises(ApiError) as caught:
        client.list_items()
    error = caught.value
    assert error.kind == "network" and error.is_connection_error
    assert error.status_code is None
    assert "http://test" in error.message


def test_timeout_is_a_connection_error():
    def too_slow(request):
        raise httpx.ReadTimeout("timed out")

    client, _ = make_client(too_slow)
    with pytest.raises(ApiError) as caught:
        client.health()
    assert caught.value.kind == "timeout" and caught.value.is_connection_error
    assert "did not answer" in caught.value.message
