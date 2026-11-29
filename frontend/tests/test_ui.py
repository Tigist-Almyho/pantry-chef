"""UI tests: the real Streamlit app (app.py) driven with Streamlit's AppTest.

The app runs against the REAL backend started by conftest.py (BACKEND_URL is
pointed at it), so these tests verify the full chain: widget -> api_client ->
HTTP -> FastAPI -> SQLite -> back to the screen. Results are double-checked by
asking the backend directly through `api`.
"""

from __future__ import annotations

import socket
import uuid
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

APP_PATH = Path(__file__).resolve().parents[1] / "app.py"


def free_port() -> int:
    """A port that nothing is listening on."""
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def new_app(url: str, monkeypatch) -> AppTest:
    monkeypatch.setenv("BACKEND_URL", url)
    at = AppTest.from_file(str(APP_PATH), default_timeout=60)
    at.run()
    assert not at.exception, [e.value for e in at.exception]
    return at


@pytest.fixture
def app(backend_url, api, monkeypatch) -> AppTest:
    """The app, freshly loaded against an empty pantry."""
    return new_app(backend_url, monkeypatch)


def page_text(at: AppTest) -> str:
    """All user-visible text and table contents of the page, as one string."""
    parts: list[str] = []
    for group in (at.success, at.error, at.warning, at.info, at.markdown, at.caption, at.subheader):
        parts.extend(str(element.value) for element in group)
    parts.extend(frame.value.to_string() for frame in at.dataframe)
    return "\n".join(parts)


def texts(elements) -> list[str]:
    return [str(element.value) for element in elements]


def add_receipt_line(at: AppTest, name, category, quantity, unit) -> AppTest:
    at.text_input(key="receipt_name").input(name)
    at.text_input(key="receipt_category").input(category)
    at.number_input(key="receipt_quantity").set_value(quantity)
    at.text_input(key="receipt_unit").input(unit)
    at.button(key="receipt_add").click().run()
    assert not at.exception
    return at


# ------------------------------ error states ------------------------------ #


def test_unreachable_backend_shows_a_helpful_error(monkeypatch):
    at = new_app(f"http://127.0.0.1:{free_port()}", monkeypatch)  # nothing listens here
    errors = texts(at.error)
    assert any("Cannot reach the backend" in message for message in errors)
    assert not at.tabs  # the app stops instead of showing broken tabs
    assert at.button(key="retry")


# ------------------------------ empty states ------------------------------ #


def test_empty_pantry_shows_empty_state(app):
    assert any("Your pantry is empty" in message for message in texts(app.info))


def test_reduce_tab_explains_that_an_empty_pantry_has_nothing_to_reduce(app):
    assert any("nothing to reduce" in message for message in texts(app.info))


def test_only_cookable_filter_shows_empty_state_when_nothing_is_cookable(app):
    app.toggle(key="only_cookable").set_value(True).run()
    assert any("None of your recipes can be cooked" in message for message in texts(app.info))


# ------------------------------ pantry flow -------------------------------- #


def test_add_item_through_the_form(app, api):
    app.text_input(key="add_name").input("Milk")
    app.text_input(key="add_category").input("dairy")
    app.number_input(key="add_quantity").set_value(2)
    app.text_input(key="add_unit").input("liters")
    app.button(key="add_submit").click().run()

    assert not app.exception
    assert any("Added Milk" in message for message in texts(app.success))
    assert "Milk" in page_text(app)
    [item] = api.list_items()  # really stored by the backend
    assert (item["name"], item["category"], item["quantity"], item["unit"]) == ("Milk", "dairy", 2, "liters")


def test_add_item_with_empty_fields_is_blocked_with_messages(app, api):
    app.button(key="add_submit").click().run()
    errors = texts(app.error)
    assert "Name is required." in errors and "Category is required." in errors
    assert api.list_items() == []


def test_existing_items_are_listed_and_filterable_by_category(backend_url, api, monkeypatch):
    api.create_item("Milk", "dairy", 1, "liters")
    api.create_item("Carrot", "vegetables", 3, "units")
    at = new_app(backend_url, monkeypatch)
    assert "Milk" in page_text(at) and "Carrot" in page_text(at)

    at.selectbox(key="pantry_category").select("dairy").run()
    shown = at.dataframe[0].value
    assert list(shown["Name"]) == ["Milk"]


# ------------------------- scan -> reduce -> cook flows --------------------- #


def test_scan_receipt_then_cook_a_recipe_updates_the_pantry(app, api):
    add_receipt_line(app, "Eggs", "dairy", 6, "units")
    add_receipt_line(app, "Cheese", "dairy", 100, "grams")
    app.button(key="receipt_submit").click().run()

    assert not app.exception
    assert any("2 new item(s)" in message for message in texts(app.success))
    assert {(i["name"], i["quantity"]) for i in api.list_items()} == {("Eggs", 6), ("Cheese", 100)}

    omelette = next(r for r in api.list_recipes() if r["name"] == "Cheese Omelette")
    app.button(key=f"cook_{omelette['id']}").click().run()

    assert not app.exception
    assert any("Cooked Cheese Omelette" in message for message in texts(app.success))
    assert {(i["name"], i["quantity"]) for i in api.list_items()} == {("Eggs", 3), ("Cheese", 50)}


def test_scanning_again_merges_quantities_and_shows_updated_summary(backend_url, api, monkeypatch):
    api.create_item("Eggs", "dairy", 6, "units")
    at = new_app(backend_url, monkeypatch)

    add_receipt_line(at, "eggs", "dairy", 6, "units")
    at.button(key="receipt_submit").click().run()

    assert any("1 updated" in message for message in texts(at.success))
    assert [(i["name"], i["quantity"]) for i in api.list_items()] == [("Eggs", 12)]


def test_reduce_stock_shows_fifo_adjustments(backend_url, api, monkeypatch):
    later = api.create_item("Flour", "dry", 100, "grams", "2030-06-01")
    sooner = api.create_item("Flour", "dry", 100, "grams", "2030-01-01")
    at = new_app(backend_url, monkeypatch)

    at.session_state["reduce_reason"] = "wasted"
    at.number_input(key="reduce_quantity").set_value(150)
    at.button(key="reduce_add").click().run()
    at.button(key="reduce_submit").click().run()

    assert not at.exception
    assert any("Stock reduced (Wasted" in message for message in texts(at.success))
    assert api.get_item(sooner["id"])["quantity"] == 0  # earliest expiry used first
    assert api.get_item(later["id"])["quantity"] == 50


def test_reduce_more_than_in_stock_shows_the_insufficient_items(backend_url, api, monkeypatch):
    item = api.create_item("Eggs", "dairy", 2, "units")
    at = new_app(backend_url, monkeypatch)

    at.number_input(key="reduce_quantity").set_value(5)
    at.button(key="reduce_add").click().run()
    at.button(key="reduce_submit").click().run()

    assert any("Not enough stock" in message for message in texts(at.error))
    assert "Missing" in page_text(at)  # the insufficient_items table
    assert api.get_item(item["id"])["quantity"] == 2  # nothing changed


# ------------------------------ recipes flow -------------------------------- #


def create_recipe_through_ui(at: AppTest, name: str) -> AppTest:
    at.text_input(key="recipe_name").input(name)
    at.text_input(key="recipe_ing_name").input("Bread")
    at.number_input(key="recipe_ing_quantity").set_value(2)
    at.button(key="recipe_ing_add").click().run()
    at.button(key="recipe_submit").click().run()
    assert not at.exception
    return at


def test_create_recipe_then_duplicate_name_shows_a_409_message(app, api):
    name = f"UI Toast {uuid.uuid4().hex[:8]}"

    create_recipe_through_ui(app, name)
    assert any(f"Recipe '{name}' was created" in message for message in texts(app.success))
    assert name in [r["name"] for r in api.list_recipes()]
    assert any(name in expander.label for expander in app.expander)

    create_recipe_through_ui(app, name)
    assert any("already exists" in message for message in texts(app.warning))


def test_recipe_without_ingredients_is_blocked_before_calling_the_backend(app, api):
    app.text_input(key="recipe_name").input("No ingredients")
    app.button(key="recipe_submit").click().run()
    assert "Add at least one ingredient." in texts(app.error)
    assert "No ingredients" not in [r["name"] for r in api.list_recipes()]


# ---------------------- edit / clear expiry / delete / flags ---------------- #


def test_edit_item_quantity(backend_url, api, monkeypatch):
    item = api.create_item("Milk", "dairy", 2, "liters", "2030-01-31")
    at = new_app(backend_url, monkeypatch)

    at.number_input(key=f"edit_quantity_{item['id']}").set_value(7.5)
    at.button(key="edit_submit").click().run()

    assert not at.exception
    assert any("Saved Milk" in message for message in texts(at.success))
    updated = api.get_item(item["id"])
    assert updated["quantity"] == 7.5
    assert updated["expiry_date"] == "2030-01-31"  # untouched fields are kept


def test_remove_expiry_date_sends_null_to_the_backend(backend_url, api, monkeypatch):
    item = api.create_item("Milk", "dairy", 2, "liters", "2030-01-31")
    at = new_app(backend_url, monkeypatch)

    at.checkbox(key=f"edit_remove_expiry_{item['id']}").check()
    at.button(key="edit_submit").click().run()

    assert not at.exception
    assert api.get_item(item["id"])["expiry_date"] is None


def test_edit_with_empty_name_is_blocked_before_calling_the_backend(backend_url, api, monkeypatch):
    item = api.create_item("Milk", "dairy", 2, "liters")
    at = new_app(backend_url, monkeypatch)

    at.text_input(key=f"edit_name_{item['id']}").input("   ")
    at.button(key="edit_submit").click().run()

    assert "Name is required." in texts(at.error)
    assert api.get_item(item["id"])["name"] == "Milk"


def test_delete_needs_confirmation_then_removes_the_item(backend_url, api, monkeypatch):
    item = api.create_item("Milk", "dairy", 2, "liters")
    at = new_app(backend_url, monkeypatch)

    at.button(key="delete_submit").click().run()  # not confirmed yet
    assert any("confirmation box" in message for message in texts(at.warning))
    assert len(api.list_items()) == 1

    at.checkbox(key=f"confirm_delete_{item['id']}").check()
    at.button(key="delete_submit").click().run()

    assert not at.exception
    assert any("Deleted Milk" in message for message in texts(at.success))
    assert api.list_items() == []
    assert any("Your pantry is empty" in message for message in texts(at.info))


def test_expired_items_are_flagged(backend_url, api, monkeypatch):
    api.create_item("Old Milk", "dairy", 1, "liters", "2000-01-01")
    api.create_item("Rice", "dry", 1, "kg")
    at = new_app(backend_url, monkeypatch)

    assert any("1 expired item(s): Old Milk" in message for message in texts(at.warning))
    table = at.dataframe[0].value
    status = dict(zip(table["Name"], table["Status"]))
    assert "Expired" in status["Old Milk"]
    assert status["Rice"] == "-"


# ----------------------- client-side validation (no request) ---------------- #


def test_receipt_line_with_zero_quantity_is_blocked(app, api):
    add_receipt_line(app, "Milk", "dairy", 0, "liters")
    assert "Quantity must be greater than 0." in texts(app.error)
    assert any("no lines yet" in message for message in texts(app.info))  # nothing was added


def test_receipt_import_button_only_appears_once_there_are_lines(app):
    keys = [button.key for button in app.button]
    assert "receipt_submit" not in keys
    add_receipt_line(app, "Milk", "dairy", 2, "liters")
    assert "receipt_submit" in [button.key for button in app.button]


def test_item_name_longer_than_the_backend_allows_is_blocked(app, api):
    app.text_input(key="add_name").input("x" * 101)
    app.text_input(key="add_category").input("dairy")
    app.button(key="add_submit").click().run()
    assert any("Name is too long" in message for message in texts(app.error))
    assert api.list_items() == []
