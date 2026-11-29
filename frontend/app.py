"""PantryChef - Streamlit frontend (EX2).

Run with:  uv run streamlit run app.py --server.port 8501

All data comes from the FastAPI backend, strictly over HTTP (see api_client.py).
The backend URL is read from the BACKEND_URL environment variable
(default: http://127.0.0.1:8000). This file never touches the database.
"""

from __future__ import annotations

from datetime import date
from typing import Any, Callable

import pandas as pd
import streamlit as st

from api_client import ApiError, PantryClient
from helpers import (
    expiry_label,
    expiry_level,
    fmt,
    norm,
    stock_totals,
    validate_ingredient,
    validate_item_fields,
    validate_recipe,
)

REASONS = {
    "expired": "Expired",
    "wasted": "Wasted / thrown away",
    "removed": "Removed from the fridge",
    "other": "Other",
}
# Table headers used when the backend returns structured 400 rows.
ROW_HEADERS = {
    "name": "Product",
    "unit": "Unit",
    "required": "Required",
    "available": "Available",
    "missing": "Missing",
}


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #


def reset_keys(*keys: str) -> None:
    """Forget widget state so the widgets show their defaults again."""
    for key in keys:
        st.session_state.pop(key, None)


def flash(kind: str, message: str) -> None:
    """Queue a message that survives the next st.rerun()."""
    st.session_state.setdefault("_flash", []).append((kind, message))


def render_flash() -> None:
    for kind, message in st.session_state.pop("_flash", []):
        getattr(st, kind)(message)


def load(fn: Callable[..., Any], *args: Any, spinner: str = "Loading...", **kwargs: Any):
    """Run a backend call behind a spinner (loading state). Returns (result, error)."""
    try:
        with st.spinner(spinner):
            return fn(*args, **kwargs), None
    except ApiError as exc:
        return None, exc


def rows_table(rows: list[dict[str, Any]]) -> None:
    frame = pd.DataFrame(rows).rename(columns=ROW_HEADERS)
    st.dataframe(frame, hide_index=True)


def show_error(exc: ApiError, action: str = "") -> None:
    """Render an API error with a message that fits its status code (error state)."""
    prefix = f"{action}: " if action else ""
    if exc.is_connection_error:
        st.error(
            f"{prefix}{exc.message} Start the backend or check the BACKEND_URL setting, then try again."
        )
    elif exc.status_code == 400:
        st.error(f"{prefix}{exc.message}")
        if exc.rows:
            rows_table(exc.rows)
    elif exc.status_code == 404:
        st.warning(f"{prefix}{exc.message} It may have been removed already - the page was refreshed.")
    elif exc.status_code == 409:
        st.warning(f"{prefix}{exc.message}. Choose a different name.")
    elif exc.status_code == 422:
        st.error(f"{prefix}the backend rejected some values:")
        for line in exc.field_errors or [exc.message]:
            st.markdown(f"- {line}")
    else:
        st.error(f"{prefix}{exc.message}")


def show_input_errors(errors: list[str]) -> None:
    for message in errors:
        st.error(message)


class RunData:
    """Fetches the inventory at most once per script run."""

    def __init__(self, client: PantryClient) -> None:
        self.client = client
        self._items: list[dict[str, Any]] | None = None

    def items(self) -> list[dict[str, Any]]:
        if self._items is None:
            self._items = self.client.list_items()
        return self._items


def line_controls(prefix: str, lines: list[dict[str, Any]], submit_label: str) -> bool:
    """Remove / clear / submit buttons under a line builder. True when submit was clicked."""
    left, middle, right = st.columns([1, 1, 2])
    if left.button("Remove last line", key=f"{prefix}_remove_last", disabled=not lines):
        lines.pop()
        st.rerun()
    if middle.button("Clear all", key=f"{prefix}_clear", disabled=not lines):
        lines.clear()
        st.rerun()
    return right.button(submit_label, key=f"{prefix}_submit", type="primary")


# --------------------------------------------------------------------------- #
# Tab 1: Pantry (GET/POST/PUT/DELETE /items)
# --------------------------------------------------------------------------- #


def items_frame(items: list[dict[str, Any]]) -> pd.DataFrame:
    today = date.today()
    return pd.DataFrame(
        [
            {
                "ID": item["id"],
                "Name": item["name"],
                "Category": item["category"],
                "Quantity": item["quantity"],
                "Unit": item["unit"],
                "Expiry date": item["expiry_date"] or "-",
                "Status": expiry_label(item["expiry_date"], today),
                "Added": item["created_at"][:16].replace("T", " "),
            }
            for item in items
        ]
    )


def render_add_item_form(client: PantryClient, expanded: bool) -> None:
    with st.expander("Add an item", expanded=expanded):
        with st.form("add_item_form"):
            col1, col2 = st.columns(2)
            name = col1.text_input("Name", key="add_name")
            category = col2.text_input(
                "Category", key="add_category", placeholder="dairy, vegetables, dry, spices..."
            )
            col3, col4, col5 = st.columns(3)
            quantity = col3.number_input(
                "Quantity", min_value=0.0, value=1.0, step=1.0, format="%g", key="add_quantity"
            )
            unit = col4.text_input("Unit", value="units", key="add_unit")
            expiry = col5.date_input("Expiry date (optional)", value=None, key="add_expiry")
            submitted = st.form_submit_button("Add item", key="add_submit")

    if not submitted:
        return
    errors = validate_item_fields(name, category, unit, quantity)
    if errors:
        show_input_errors(errors)
        return
    created, err = load(
        client.create_item,
        name.strip(),
        category.strip(),
        quantity,
        unit.strip(),
        expiry,
        spinner="Adding item...",
    )
    if err:
        show_error(err, "Could not add the item")
        return
    reset_keys("add_name", "add_category", "add_quantity", "add_unit", "add_expiry")
    flash("success", f"Added {created['name']} ({fmt(created['quantity'])} {created['unit']}).")
    st.rerun()


def render_edit_item(client: PantryClient, items: list[dict[str, Any]]) -> None:
    st.markdown("#### Edit or delete an item")
    labels = {
        item["id"]: f"#{item['id']} - {item['name']} ({fmt(item['quantity'])} {item['unit']})"
        for item in items
    }
    ids = list(labels)
    if st.session_state.get("edit_item_id") not in ids:
        reset_keys("edit_item_id")
    item_id = st.selectbox("Choose an item", ids, format_func=labels.get, key="edit_item_id")
    item = next(i for i in items if i["id"] == item_id)

    with st.form(f"edit_form_{item_id}"):
        col1, col2 = st.columns(2)
        name = col1.text_input("Name", value=item["name"], key=f"edit_name_{item_id}")
        category = col2.text_input("Category", value=item["category"], key=f"edit_category_{item_id}")
        col3, col4, col5 = st.columns(3)
        quantity = col3.number_input(
            "Quantity",
            min_value=0.0,
            value=float(item["quantity"]),
            step=1.0,
            format="%g",
            key=f"edit_quantity_{item_id}",
        )
        unit = col4.text_input("Unit", value=item["unit"], key=f"edit_unit_{item_id}")
        expiry = col5.date_input(
            "Expiry date",
            value=date.fromisoformat(item["expiry_date"]) if item["expiry_date"] else None,
            key=f"edit_expiry_{item_id}",
        )
        remove_expiry = st.checkbox(
            "Remove the expiry date", key=f"edit_remove_expiry_{item_id}"
        )
        saved = st.form_submit_button("Save changes", key="edit_submit")

    if saved:
        errors = validate_item_fields(name, category, unit, quantity)
        if errors:
            show_input_errors(errors)
        else:
            fields = {
                "name": name.strip(),
                "category": category.strip(),
                "quantity": quantity,
                "unit": unit.strip(),
                "expiry_date": None if remove_expiry else expiry,  # None clears the date
            }
            updated, err = load(client.update_item, item_id, fields, spinner="Saving...")
            if err:
                show_error(err, "Could not save the item")
                if err.status_code == 404:
                    st.rerun()
            else:
                flash("success", f"Saved {updated['name']}.")
                st.rerun()

    confirmed = st.checkbox("Yes, delete this item", key=f"confirm_delete_{item_id}")
    if st.button("Delete item", key="delete_submit"):
        if not confirmed:
            st.warning("Tick the confirmation box first to delete the item.")
        else:
            _, err = load(client.delete_item, item_id, spinner="Deleting...")
            if err:
                show_error(err, "Could not delete the item")
                if err.status_code == 404:
                    st.rerun()
            else:
                flash("success", f"Deleted {item['name']}.")
                st.rerun()


def render_pantry(client: PantryClient, data: RunData) -> None:
    st.subheader("Pantry inventory")
    all_items, err = load(data.items, spinner="Loading the pantry...")
    if err:
        show_error(err, "Could not load the pantry")
        return

    categories = sorted({item["category"] for item in all_items}, key=str.casefold)
    options = ["All categories", *categories]
    if st.session_state.get("pantry_category") not in options:
        reset_keys("pantry_category")
    choice = st.selectbox("Filter by category", options, key="pantry_category")

    if choice == options[0]:
        items = all_items
    else:
        items, err = load(client.list_items, category=choice, spinner="Filtering...")
        if err:
            show_error(err, "Could not filter the pantry")
            return

    if not all_items:
        st.info("Your pantry is empty. Add an item below, or scan a receipt in the next tab.")
    elif not items:
        st.info(f"No items in the category '{choice}'.")
    else:
        today = date.today()
        levels = [expiry_level(i["expiry_date"], today) for i in items]
        expired = [i["name"] for i, level in zip(items, levels) if level == "expired"]
        col1, col2, col3 = st.columns(3)
        col1.metric("Items shown", len(items))
        col2.metric("Expiring soon", levels.count("soon"))
        col3.metric("Expired", len(expired))
        if expired:
            st.warning(f"{len(expired)} expired item(s): {', '.join(expired)}. Reduce their stock in the 'Reduce stock' tab.")
        st.dataframe(items_frame(items), hide_index=True)

    render_add_item_form(client, expanded=not all_items)
    if items:
        render_edit_item(client, items)


# --------------------------------------------------------------------------- #
# Tab 2: Receipt / fridge scan (POST /receipts/scan)
# --------------------------------------------------------------------------- #

SAMPLE_RECEIPT = [
    {"name": "Milk", "category": "dairy", "quantity": 2.0, "unit": "liters", "expiry_date": None},
    {"name": "Eggs", "category": "dairy", "quantity": 12.0, "unit": "units", "expiry_date": None},
    {"name": "Flour", "category": "dry", "quantity": 1000.0, "unit": "grams", "expiry_date": None},
]


def render_scan_result(result: dict[str, Any]) -> None:
    st.success(
        f"Receipt imported: {result['items_added']} new item(s), "
        f"{result['items_updated']} updated."
    )
    col1, col2 = st.columns(2)
    col1.metric("New items", result["items_added"])
    col2.metric("Updated items", result["items_updated"])
    if result["added"]:
        st.markdown("**New items**")
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "Item": r["item"]["name"],
                        "Category": r["item"]["category"],
                        "Quantity added": r["quantity_added"],
                        "Unit": r["item"]["unit"],
                        "Expiry date": r["item"]["expiry_date"] or "-",
                    }
                    for r in result["added"]
                ]
            ),
            hide_index=True,
        )
    if result["updated"]:
        st.markdown("**Updated items** (quantity added to the existing stock)")
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "Item": r["item"]["name"],
                        "Unit": r["item"]["unit"],
                        "Before": r["previous_quantity"],
                        "Added": r["quantity_added"],
                        "Now": r["item"]["quantity"],
                        "Expiry date": r["item"]["expiry_date"] or "-",
                    }
                    for r in result["updated"]
                ]
            ),
            hide_index=True,
        )
    if st.button("Hide summary", key="receipt_dismiss"):
        reset_keys("receipt_result")
        st.rerun()


def render_receipt(client: PantryClient) -> None:
    st.subheader("Receipt / fridge scan")
    st.caption(
        "Build the list of scanned items, then import it in one step. Items that already exist "
        "(same name and unit) get their quantity increased instead of being duplicated."
    )
    lines: list[dict[str, Any]] = st.session_state.setdefault("receipt_lines", [])

    if "receipt_result" in st.session_state:
        render_scan_result(st.session_state["receipt_result"])
        st.divider()

    with st.form("receipt_line_form"):
        cols = st.columns([3, 2, 1.5, 1.5, 2])
        name = cols[0].text_input("Name", key="receipt_name")
        category = cols[1].text_input("Category", key="receipt_category")
        quantity = cols[2].number_input(
            "Quantity", min_value=0.0, value=1.0, step=1.0, format="%g", key="receipt_quantity"
        )
        unit = cols[3].text_input("Unit", value="units", key="receipt_unit")
        expiry = cols[4].date_input("Expiry (optional)", value=None, key="receipt_expiry")
        added = st.form_submit_button("Add line to receipt", key="receipt_add")

    if added:
        errors = validate_item_fields(name, category, unit, quantity, positive=True)
        if errors:
            show_input_errors(errors)
        else:
            lines.append(
                {
                    "name": name.strip(),
                    "category": category.strip(),
                    "quantity": quantity,
                    "unit": unit.strip(),
                    "expiry_date": expiry.isoformat() if expiry else None,
                }
            )
            reset_keys(
                "receipt_name", "receipt_category", "receipt_quantity", "receipt_unit", "receipt_expiry"
            )
            st.rerun()

    if not lines:
        st.info("The receipt has no lines yet. Add items above, or start from a sample receipt.")
        if st.button("Load sample receipt", key="receipt_sample"):
            lines.extend(dict(line) for line in SAMPLE_RECEIPT)
            st.rerun()
        return

    st.markdown(f"**Receipt lines ({len(lines)})**")
    st.dataframe(
        pd.DataFrame(lines).rename(
            columns={
                "name": "Name",
                "category": "Category",
                "quantity": "Quantity",
                "unit": "Unit",
                "expiry_date": "Expiry date",
            }
        ),
        hide_index=True,
    )
    if line_controls("receipt", lines, "Import receipt"):
        result, err = load(client.scan_receipt, lines, spinner="Importing receipt...")
        if err:
            show_error(err, "The receipt was not imported (nothing was changed)")
        else:
            st.session_state["receipt_result"] = result
            lines.clear()
            st.rerun()


# --------------------------------------------------------------------------- #
# Tab 3: Manual stock reduction (POST /items/reduce)
# --------------------------------------------------------------------------- #


def render_reduce_result(result: dict[str, Any]) -> None:
    st.success(
        f"Stock reduced ({REASONS.get(result['reason'], result['reason'])}): "
        f"{result['items_reduced']} product(s) updated."
    )
    st.caption("Rows with the earliest expiry date are reduced first (FIFO).")
    for line in result["results"]:
        st.markdown(f"**{line['name']}**: reduced by {fmt(line['quantity_reduced'])} {line['unit']}")
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "Item #": adj["item_id"],
                        "Expiry date": adj["expiry_date"] or "-",
                        "Before": adj["previous_quantity"],
                        "After": adj["new_quantity"],
                        "Removed": adj["quantity_removed"],
                    }
                    for adj in line["adjustments"]
                ]
            ),
            hide_index=True,
        )
    if st.button("Hide summary", key="reduce_dismiss"):
        reset_keys("reduce_result")
        st.rerun()


def render_reduce(client: PantryClient, data: RunData) -> None:
    st.subheader("Reduce stock")
    st.caption(
        "Record food that was thrown away, expired or taken out. All lines are applied together: "
        "if any product has too little stock, nothing is changed."
    )
    items, err = load(data.items, spinner="Loading the pantry...")
    if err:
        show_error(err, "Could not load the pantry")
        return

    lines: list[dict[str, Any]] = st.session_state.setdefault("reduce_lines", [])

    if "reduce_result" in st.session_state:
        render_reduce_result(st.session_state["reduce_result"])
        st.divider()

    totals = stock_totals(items)
    if not totals:
        st.info("The pantry is empty, so there is nothing to reduce yet.")
        return

    products = {
        f"{t['name']} ({t['unit']}) - {fmt(t['quantity'])} in stock": t for t in totals.values()
    }
    labels = list(products)
    if st.session_state.get("reduce_product") not in labels:
        reset_keys("reduce_product")

    reason = st.selectbox(
        "Reason", list(REASONS), format_func=REASONS.get, key="reduce_reason"
    )
    with st.form("reduce_line_form"):
        col1, col2 = st.columns([3, 1])
        label = col1.selectbox("Product", labels, key="reduce_product")
        quantity = col2.number_input(
            "Quantity", min_value=0.0, value=1.0, step=1.0, format="%g", key="reduce_quantity"
        )
        added = st.form_submit_button("Add line", key="reduce_add")

    if added:
        if quantity <= 0:
            show_input_errors(["Quantity must be greater than 0."])
        else:
            product = products[label]
            lines.append({"name": product["name"], "quantity": quantity, "unit": product["unit"]})
            reset_keys("reduce_quantity")
            st.rerun()

    if not lines:
        st.info("No lines yet. Choose a product and a quantity, then add the line.")
        return

    st.markdown(f"**Lines to reduce ({len(lines)})**")
    st.dataframe(
        pd.DataFrame(lines).rename(columns={"name": "Product", "quantity": "Quantity", "unit": "Unit"}),
        hide_index=True,
    )
    if line_controls("reduce", lines, "Reduce stock"):
        result, err = load(client.reduce_items, lines, reason, spinner="Reducing stock...")
        if err:
            show_error(err, "Stock was not reduced (nothing was changed)")
        else:
            st.session_state["reduce_result"] = result
            lines.clear()
            st.rerun()


# --------------------------------------------------------------------------- #
# Tab 4: Recipes (GET /recipes/suggestions, POST /recipes, POST /recipes/{id}/cook)
# --------------------------------------------------------------------------- #


def render_cook_result(result: dict[str, Any]) -> None:
    st.success(f"Cooked {result['recipe_name']}. The pantry has been updated.")
    deducted = ", ".join(f"{fmt(d['quantity'])} {d['unit']} {d['name']}" for d in result["deducted"])
    st.caption(f"Deducted: {deducted}")
    with st.expander("Pantry after cooking", expanded=False):
        if result["inventory"]:
            st.dataframe(items_frame(result["inventory"]), hide_index=True)
        else:
            st.info("The pantry is empty.")
    if st.button("Hide summary", key="cook_dismiss"):
        reset_keys("cook_result")
        st.rerun()


def render_recipe_card(client: PantryClient, recipe: dict[str, Any], totals: dict) -> None:
    missing = recipe["missing_ingredients"]
    badge = "Can cook now" if recipe["can_cook"] else f"Missing {len(missing)} ingredient(s)"
    with st.expander(f"{recipe['name']} - {badge}"):
        st.dataframe(
            pd.DataFrame(
                [
                    {
                        "Ingredient": ing["name"],
                        "Needed": ing["quantity"],
                        "Unit": ing["unit"],
                        "In pantry": totals.get(norm(ing["name"], ing["unit"]), {}).get("quantity", 0),
                    }
                    for ing in recipe["ingredients"]
                ]
            ),
            hide_index=True,
        )
        if missing:
            st.warning("Missing ingredients:")
            rows_table(missing)
        if recipe["instructions"]:
            st.markdown(recipe["instructions"])
        if st.button(
            "Cook this recipe",
            key=f"cook_{recipe['id']}",
            disabled=not recipe["can_cook"],
            help=None if recipe["can_cook"] else "Some ingredients are missing.",
        ):
            result, err = load(client.cook_recipe, recipe["id"], spinner="Cooking...")
            if err:
                show_error(err, f"Could not cook {recipe['name']}")
            else:
                st.session_state["cook_result"] = result
                st.rerun()


def render_create_recipe(client: PantryClient) -> None:
    lines: list[dict[str, Any]] = st.session_state.setdefault("recipe_lines", [])
    with st.expander("Create a recipe"):
        name = st.text_input("Recipe name", key="recipe_name")
        instructions = st.text_area("Instructions (optional)", key="recipe_instructions")

        with st.form("recipe_ingredient_form"):
            cols = st.columns([3, 1.5, 1.5])
            ing_name = cols[0].text_input("Ingredient", key="recipe_ing_name")
            ing_quantity = cols[1].number_input(
                "Quantity", min_value=0.0, value=1.0, step=1.0, format="%g", key="recipe_ing_quantity"
            )
            ing_unit = cols[2].text_input("Unit", value="units", key="recipe_ing_unit")
            added = st.form_submit_button("Add ingredient", key="recipe_ing_add")

        if added:
            errors = validate_ingredient(ing_name, ing_quantity, ing_unit, lines)
            if errors:
                show_input_errors(errors)
            else:
                lines.append(
                    {"name": ing_name.strip(), "quantity": ing_quantity, "unit": ing_unit.strip()}
                )
                reset_keys("recipe_ing_name", "recipe_ing_quantity", "recipe_ing_unit")
                st.rerun()

        if lines:
            st.markdown(f"**Ingredients ({len(lines)})**")
            st.dataframe(
                pd.DataFrame(lines).rename(
                    columns={"name": "Ingredient", "quantity": "Quantity", "unit": "Unit"}
                ),
                hide_index=True,
            )
        else:
            st.info("No ingredients yet. Add at least one.")

        if line_controls("recipe", lines, "Save recipe"):
            errors = validate_recipe(name, instructions, lines)
            if errors:
                show_input_errors(errors)
                return
            created, err = load(
                client.create_recipe, name.strip(), lines, instructions.strip(), spinner="Saving recipe..."
            )
            if err:
                show_error(err, "The recipe was not saved")
                return
            lines.clear()
            reset_keys("recipe_name", "recipe_instructions")
            flash("success", f"Recipe '{created['name']}' was created.")
            st.rerun()


def render_recipes(client: PantryClient, data: RunData) -> None:
    st.subheader("Recipes")
    if "cook_result" in st.session_state:
        render_cook_result(st.session_state["cook_result"])
        st.divider()

    only_cookable = st.toggle("Only show recipes I can cook now", key="only_cookable")
    recipes, err = load(client.suggestions, only_cookable, spinner="Checking what you can cook...")
    if err:
        show_error(err, "Could not load recipes")
        return
    items, err = load(data.items, spinner="Loading the pantry...")
    if err:
        show_error(err, "Could not load the pantry")
        return

    if not recipes:
        if only_cookable:
            st.info(
                "None of your recipes can be cooked with the current pantry. "
                "Turn the filter off to see what is missing, or add stock."
            )
        else:
            st.info("There are no recipes yet. Create one below.")
    else:
        cookable = sum(r["can_cook"] for r in recipes)
        st.caption(f"{len(recipes)} recipe(s) shown, {cookable} can be cooked right now.")
        totals = stock_totals(items)
        for recipe in recipes:
            render_recipe_card(client, recipe, totals)

    render_create_recipe(client)


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #


def main() -> None:
    st.set_page_config(page_title="PantryChef", page_icon="🥫", layout="wide")
    client = PantryClient()

    with st.sidebar:
        st.header("PantryChef")
        st.caption(f"Backend: {client.base_url}")
        st.caption("This app talks to the backend only over HTTP.")

    st.title("🥫 PantryChef")
    render_flash()

    _, err = load(client.health, spinner="Connecting to the backend...")
    if err:
        show_error(err, "Backend unavailable")
        st.code("cd backend\nuv run uvicorn main:app --reload", language="bash")
        st.button("Retry connection", key="retry")
        st.stop()
    st.sidebar.success("Backend connected")

    data = RunData(client)
    pantry_tab, scan_tab, reduce_tab, recipes_tab = st.tabs(
        ["Pantry", "Receipt / fridge scan", "Reduce stock", "Recipes"]
    )
    with pantry_tab:
        render_pantry(client, data)
    with scan_tab:
        render_receipt(client)
    with reduce_tab:
        render_reduce(client, data)
    with recipes_tab:
        render_recipes(client, data)


main()
