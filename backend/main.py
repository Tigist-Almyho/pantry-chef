"""PantryChef - a smart pantry & fridge inventory backend (EX1)."""

import os
from collections.abc import Iterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Response, status
from pydantic import field_validator
from sqlalchemy import func
from sqlmodel import Field, Session, SQLModel, create_engine, select

# --------------------------------------------------------------------------- #
# Database setup
# --------------------------------------------------------------------------- #

DEFAULT_DB_PATH = Path(__file__).resolve().parent / "pantry.db"
DATABASE_URL = os.getenv("DATABASE_URL", f"sqlite:///{DEFAULT_DB_PATH}")

engine = create_engine(
    DATABASE_URL,
    connect_args={"check_same_thread": False},  # required for SQLite + FastAPI
)


def create_db_and_tables() -> None:
    SQLModel.metadata.create_all(engine)


def get_session() -> Iterator[Session]:
    with Session(engine) as session:
        yield session


# --------------------------------------------------------------------------- #
# Models
# --------------------------------------------------------------------------- #


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def _strip(value: Any) -> Any:
    return value.strip() if isinstance(value, str) else value


class ItemBase(SQLModel):
    name: str
    category: str = Field(index=True)
    quantity: float
    unit: str = "units"
    expiry_date: date | None = None


class Item(ItemBase, table=True):
    """Database table model."""

    id: int | None = Field(default=None, primary_key=True)
    created_at: datetime = Field(default_factory=utcnow)


class ItemCreate(SQLModel):
    """Request body for POST /items (validated)."""

    name: str = Field(min_length=1, max_length=100)
    category: str = Field(min_length=1, max_length=50)
    quantity: float = Field(ge=0)
    unit: str = Field(default="units", min_length=1, max_length=30)
    expiry_date: date | None = None

    @field_validator("name", "category", "unit", mode="before")
    @classmethod
    def strip_text(cls, value: Any) -> Any:
        return _strip(value)


class ItemUpdate(SQLModel):
    """Request body for PUT /items/{id}. Only the supplied fields are changed."""

    name: str | None = Field(default=None, min_length=1, max_length=100)
    category: str | None = Field(default=None, min_length=1, max_length=50)
    quantity: float | None = Field(default=None, ge=0)
    unit: str | None = Field(default=None, min_length=1, max_length=30)
    expiry_date: date | None = None  # explicit null clears the expiry date

    @field_validator("name", "category", "quantity", "unit", mode="before")
    @classmethod
    def reject_null_and_strip(cls, value: Any) -> Any:
        if value is None:
            raise ValueError("this field cannot be null")
        return _strip(value)


class ItemRead(ItemBase):
    """Response model."""

    id: int
    created_at: datetime


# --------------------------------------------------------------------------- #
# Receipt scanning models
# --------------------------------------------------------------------------- #

MAX_RECEIPT_LINES = 500


class ReceiptItem(ItemCreate):
    """One parsed receipt line. Unlike a regular item, quantity must be > 0."""

    quantity: float = Field(gt=0)


class ReceiptScanRequest(SQLModel):
    """Structured receipt (e.g. the output of an OCR / AI parsing step)."""

    items: list[ReceiptItem]

    @field_validator("items")
    @classmethod
    def validate_items(cls, value: list[ReceiptItem]) -> list[ReceiptItem]:
        if not value:
            raise ValueError("a receipt needs at least one item")
        if len(value) > MAX_RECEIPT_LINES:
            raise ValueError(f"a receipt can contain at most {MAX_RECEIPT_LINES} items")
        return value


class ReceiptLineResult(SQLModel):
    item: ItemRead
    quantity_added: float
    previous_quantity: float  # 0 for newly created items


class ReceiptScanResponse(SQLModel):
    items_added: int
    items_updated: int
    added: list[ReceiptLineResult]
    updated: list[ReceiptLineResult]


# --------------------------------------------------------------------------- #
# Recipe models
# --------------------------------------------------------------------------- #


class Recipe(SQLModel, table=True):
    """Recipe table. Ingredients live in RecipeIngredient."""

    id: int | None = Field(default=None, primary_key=True)
    name: str = Field(index=True)
    instructions: str = ""


class RecipeIngredient(SQLModel, table=True):
    """One required ingredient of a recipe."""

    id: int | None = Field(default=None, primary_key=True)
    recipe_id: int = Field(foreign_key="recipe.id", index=True)
    name: str
    quantity: float
    unit: str


def _key(name: str, unit: str) -> tuple[str, str]:
    """Normalised (name, unit) key used to match ingredients with inventory."""
    return (name.strip().casefold(), unit.strip().casefold())


class IngredientIn(SQLModel):
    name: str = Field(min_length=1, max_length=100)
    quantity: float = Field(gt=0)
    unit: str = Field(min_length=1, max_length=30)

    @field_validator("name", "unit", mode="before")
    @classmethod
    def strip_text(cls, value: Any) -> Any:
        return _strip(value)


class RecipeCreate(SQLModel):
    """Request body for POST /recipes."""

    name: str = Field(min_length=1, max_length=100)
    instructions: str = Field(default="", max_length=5000)
    ingredients: list[IngredientIn]

    @field_validator("name", "instructions", mode="before")
    @classmethod
    def strip_text(cls, value: Any) -> Any:
        return _strip(value)

    @field_validator("ingredients")
    @classmethod
    def validate_ingredients(cls, value: list[IngredientIn]) -> list[IngredientIn]:
        if not value:
            raise ValueError("a recipe needs at least one ingredient")
        seen: set[tuple[str, str]] = set()
        for ingredient in value:
            key = _key(ingredient.name, ingredient.unit)
            if key in seen:
                raise ValueError(
                    f"duplicate ingredient: {ingredient.name} ({ingredient.unit})"
                )
            seen.add(key)
        return value


class IngredientRead(SQLModel):
    name: str
    quantity: float
    unit: str


class RecipeRead(SQLModel):
    id: int
    name: str
    instructions: str
    ingredients: list[IngredientRead]


class MissingIngredient(SQLModel):
    name: str
    unit: str
    required: float
    available: float
    missing: float


class RecipeSuggestion(RecipeRead):
    can_cook: bool
    missing_ingredients: list[MissingIngredient]


class CookResult(SQLModel):
    recipe_id: int
    recipe_name: str
    deducted: list[IngredientRead]
    inventory: list[ItemRead]


# --------------------------------------------------------------------------- #
# Manual reduction (waste / expired / removed) models
# --------------------------------------------------------------------------- #

ReduceReason = Literal["wasted", "expired", "removed", "other"]


class ReduceLine(SQLModel):
    """One product to reduce. Matched to inventory by name + unit."""

    name: str = Field(min_length=1, max_length=100)
    quantity: float = Field(gt=0)
    unit: str = Field(default="units", min_length=1, max_length=30)

    @field_validator("name", "unit", mode="before")
    @classmethod
    def strip_text(cls, value: Any) -> Any:
        return _strip(value)


class ReduceRequest(SQLModel):
    """Request body for POST /items/reduce."""

    reason: ReduceReason = "other"
    items: list[ReduceLine]

    @field_validator("items")
    @classmethod
    def validate_items(cls, value: list[ReduceLine]) -> list[ReduceLine]:
        if not value:
            raise ValueError("at least one item is required")
        if len(value) > MAX_RECEIPT_LINES:
            raise ValueError(f"at most {MAX_RECEIPT_LINES} items can be reduced at once")
        return value


class ReduceAdjustment(SQLModel):
    """What happened to one inventory row."""

    item_id: int
    expiry_date: date | None
    previous_quantity: float
    new_quantity: float
    quantity_removed: float


class ReduceLineResult(SQLModel):
    name: str
    unit: str
    quantity_reduced: float
    adjustments: list[ReduceAdjustment]


class ReduceResponse(SQLModel):
    reason: ReduceReason
    items_reduced: int
    results: list[ReduceLineResult]
    inventory: list[ItemRead]


# --------------------------------------------------------------------------- #
# Sample recipes (seeded on startup when the recipes table is empty)
# --------------------------------------------------------------------------- #

SAMPLE_RECIPES: list[dict[str, Any]] = [
    {
        "name": "Pancakes",
        "instructions": "Whisk the flour, milk and eggs into a smooth batter. "
        "Fry ladlefuls in a hot, lightly oiled pan until golden on both sides.",
        "ingredients": [
            {"name": "Flour", "quantity": 200, "unit": "grams"},
            {"name": "Milk", "quantity": 0.3, "unit": "liters"},
            {"name": "Eggs", "quantity": 2, "unit": "units"},
        ],
    },
    {
        "name": "Cheese Omelette",
        "instructions": "Beat the eggs, pour into a hot pan, add grated cheese, "
        "fold the omelette in half and cook for another minute.",
        "ingredients": [
            {"name": "Eggs", "quantity": 3, "unit": "units"},
            {"name": "Cheese", "quantity": 50, "unit": "grams"},
        ],
    },
    {
        "name": "Pasta with Tomato Sauce",
        "instructions": "Boil the pasta. Simmer chopped tomatoes with garlic and "
        "olive oil for 15 minutes, then toss with the drained pasta.",
        "ingredients": [
            {"name": "Pasta", "quantity": 250, "unit": "grams"},
            {"name": "Tomatoes", "quantity": 4, "unit": "units"},
            {"name": "Garlic", "quantity": 2, "unit": "units"},
            {"name": "Olive oil", "quantity": 0.03, "unit": "liters"},
        ],
    },
    {
        "name": "Simple Vegetable Salad",
        "instructions": "Chop the cucumbers and tomatoes, dress with olive oil "
        "and serve immediately.",
        "ingredients": [
            {"name": "Cucumbers", "quantity": 2, "unit": "units"},
            {"name": "Tomatoes", "quantity": 2, "unit": "units"},
            {"name": "Olive oil", "quantity": 0.02, "unit": "liters"},
        ],
    },
]


def seed_recipes(session: Session) -> int:
    """Insert the sample recipes if the recipes table is empty.

    Returns the number of recipes created (0 if the table was not empty).
    """
    if session.exec(select(Recipe)).first() is not None:
        return 0
    for data in SAMPLE_RECIPES:
        recipe = Recipe(name=data["name"], instructions=data["instructions"])
        session.add(recipe)
        session.flush()  # assigns recipe.id
        for ingredient in data["ingredients"]:
            session.add(RecipeIngredient(recipe_id=recipe.id, **ingredient))
    session.commit()
    return len(SAMPLE_RECIPES)


# --------------------------------------------------------------------------- #
# App
# --------------------------------------------------------------------------- #


@asynccontextmanager
async def lifespan(_: FastAPI):
    create_db_and_tables()
    with Session(engine) as session:
        seed_recipes(session)
    yield


app = FastAPI(
    title="PantryChef API",
    description="Smart pantry and fridge inventory management.",
    version="1.2.0",
    lifespan=lifespan,
)


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/items", response_model=list[ItemRead])
def list_items(
    category: str | None = Query(
        default=None, description="Filter by category (case-insensitive)"
    ),
    session: Session = Depends(get_session),
) -> list[Item]:
    statement = select(Item)
    if category is not None:
        statement = statement.where(
            func.lower(Item.category) == category.strip().lower()
        )
    statement = statement.order_by(Item.id)
    return list(session.exec(statement).all())


@app.post("/items", response_model=ItemRead, status_code=status.HTTP_201_CREATED)
def create_item(payload: ItemCreate, session: Session = Depends(get_session)) -> Item:
    item = Item.model_validate(payload)
    session.add(item)
    session.commit()
    session.refresh(item)
    return item


@app.get("/items/{item_id}", response_model=ItemRead)
def get_item(item_id: int, session: Session = Depends(get_session)) -> Item:
    item = session.get(Item, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Item not found")
    return item


@app.put("/items/{item_id}", response_model=ItemRead)
def update_item(
    item_id: int,
    payload: ItemUpdate,
    session: Session = Depends(get_session),
) -> Item:
    item = session.get(Item, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Item not found")

    item.sqlmodel_update(payload.model_dump(exclude_unset=True))
    session.add(item)
    session.commit()
    session.refresh(item)
    return item


@app.delete("/items/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_item(item_id: int, session: Session = Depends(get_session)) -> Response:
    item = session.get(Item, item_id)
    if item is None:
        raise HTTPException(status_code=404, detail="Item not found")
    session.delete(item)
    session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --------------------------------------------------------------------------- #
# Inventory helpers
# --------------------------------------------------------------------------- #

EPS = 1e-9  # tolerance for float comparisons
PRECISION = 6  # decimal places kept when adding / subtracting quantities


def _clean(value: float) -> float:
    """Remove float noise such as 0.1 + 0.2 = 0.30000000000000004."""
    return round(value, PRECISION)


def _all_items(session: Session) -> list[Item]:
    return list(session.exec(select(Item).order_by(Item.id)).all())


def _stock_levels(items: list[Item]) -> dict[tuple[str, str], float]:
    """Total quantity per (name, unit), summed over duplicate inventory rows."""
    stock: dict[tuple[str, str], float] = {}
    for item in items:
        key = _key(item.name, item.unit)
        stock[key] = stock.get(key, 0.0) + item.quantity
    return stock


def _find_missing(
    ingredients: list[RecipeIngredient], stock: dict[tuple[str, str], float]
) -> list[MissingIngredient]:
    missing: list[MissingIngredient] = []
    for ingredient in ingredients:
        available = stock.get(_key(ingredient.name, ingredient.unit), 0.0)
        if available + EPS < ingredient.quantity:
            missing.append(
                MissingIngredient(
                    name=ingredient.name,
                    unit=ingredient.unit,
                    required=ingredient.quantity,
                    available=_clean(available),
                    missing=_clean(ingredient.quantity - available),
                )
            )
    return missing


def _ingredients_by_recipe(session: Session) -> dict[int, list[RecipeIngredient]]:
    grouped: dict[int, list[RecipeIngredient]] = {}
    statement = select(RecipeIngredient).order_by(RecipeIngredient.id)
    for ingredient in session.exec(statement).all():
        grouped.setdefault(ingredient.recipe_id, []).append(ingredient)
    return grouped


def _to_recipe_read(recipe: Recipe, ingredients: list[RecipeIngredient]) -> RecipeRead:
    return RecipeRead(
        id=recipe.id,
        name=recipe.name,
        instructions=recipe.instructions,
        ingredients=[
            IngredientRead(name=i.name, quantity=i.quantity, unit=i.unit)
            for i in ingredients
        ],
    )


def _deduct_fifo(
    items: list[Item], key: tuple[str, str], quantity: float
) -> list[tuple[Item, float, float]]:
    """Deduct `quantity` from the inventory rows matching `key`, FIFO by expiry.

    Rows with the earliest expiry date are used first; rows without an expiry
    date are used last (ties are broken by id). Quantities never go below 0.
    Returns (item, previous_quantity, new_quantity) for every row that changed.
    The caller must have verified that enough stock exists.
    """
    candidates = sorted(
        (i for i in items if _key(i.name, i.unit) == key),
        key=lambda i: (i.expiry_date is None, i.expiry_date or date.max, i.id),
    )
    remaining = quantity
    changes: list[tuple[Item, float, float]] = []
    for item in candidates:
        if remaining <= EPS:
            break
        take = min(item.quantity, remaining)
        if take <= 0:
            continue
        previous = item.quantity
        item.quantity = _clean(max(0.0, item.quantity - take))
        remaining -= take
        changes.append((item, previous, item.quantity))
    return changes


# --------------------------------------------------------------------------- #
# Receipt scanning (bulk import with upsert)
# --------------------------------------------------------------------------- #


@dataclass
class _ReceiptEntry:
    item: Item
    quantity_added: float
    previous_quantity: float
    is_new: bool


@app.post("/receipts/scan", response_model=ReceiptScanResponse)
def scan_receipt(
    payload: ReceiptScanRequest, session: Session = Depends(get_session)
) -> ReceiptScanResponse:
    """Add the items of a parsed receipt to the inventory.

    An item matching an existing one (same name and unit, case-insensitive) has
    its quantity increased; otherwise a new item is created. The whole receipt
    is applied in a single transaction.
    """
    index: dict[tuple[str, str], Item] = {}
    for existing in _all_items(session):
        index.setdefault(_key(existing.name, existing.unit), existing)

    touched: dict[int, _ReceiptEntry] = {}
    for line in payload.items:
        key = _key(line.name, line.unit)
        item = index.get(key)
        if item is None:
            item = Item(
                name=line.name,
                category=line.category,
                quantity=_clean(line.quantity),
                unit=line.unit,
                expiry_date=line.expiry_date,
            )
            session.add(item)
            session.flush()  # assigns item.id
            index[key] = item
            touched[item.id] = _ReceiptEntry(item, _clean(line.quantity), 0.0, True)
            continue

        entry = touched.get(item.id)
        if entry is None:
            entry = _ReceiptEntry(item, 0.0, item.quantity, False)
            touched[item.id] = entry
        item.quantity = _clean(item.quantity + line.quantity)
        if line.expiry_date is not None:
            item.expiry_date = line.expiry_date
        entry.quantity_added = _clean(entry.quantity_added + line.quantity)
        session.add(item)

    session.commit()

    added: list[ReceiptLineResult] = []
    updated: list[ReceiptLineResult] = []
    for entry in touched.values():
        result = ReceiptLineResult(
            item=ItemRead.model_validate(entry.item),
            quantity_added=entry.quantity_added,
            previous_quantity=entry.previous_quantity,
        )
        (added if entry.is_new else updated).append(result)

    return ReceiptScanResponse(
        items_added=len(added),
        items_updated=len(updated),
        added=added,
        updated=updated,
    )


# --------------------------------------------------------------------------- #
# Recipes
# --------------------------------------------------------------------------- #


@app.get("/recipes", response_model=list[RecipeRead])
def list_recipes(session: Session = Depends(get_session)) -> list[RecipeRead]:
    ingredients = _ingredients_by_recipe(session)
    recipes = session.exec(select(Recipe).order_by(Recipe.id)).all()
    return [_to_recipe_read(r, ingredients.get(r.id, [])) for r in recipes]


@app.post("/recipes", response_model=RecipeRead, status_code=status.HTTP_201_CREATED)
def create_recipe(
    payload: RecipeCreate, session: Session = Depends(get_session)
) -> RecipeRead:
    wanted = payload.name.casefold()
    for existing in session.exec(select(Recipe)).all():
        if existing.name.strip().casefold() == wanted:
            raise HTTPException(status_code=409, detail="Recipe name already exists")

    recipe = Recipe(name=payload.name, instructions=payload.instructions)
    session.add(recipe)
    session.flush()  # assigns recipe.id
    for ingredient in payload.ingredients:
        session.add(
            RecipeIngredient(
                recipe_id=recipe.id,
                name=ingredient.name,
                quantity=ingredient.quantity,
                unit=ingredient.unit,
            )
        )
    session.commit()
    session.refresh(recipe)
    stored = _ingredients_by_recipe(session).get(recipe.id, [])
    return _to_recipe_read(recipe, stored)


# NOTE: declared as a static path; it must stay distinct from /recipes/{id}/...
@app.get("/recipes/suggestions", response_model=list[RecipeSuggestion])
def suggest_recipes(
    only_cookable: bool = Query(
        default=False, description="Return only recipes that can be cooked right now"
    ),
    session: Session = Depends(get_session),
) -> list[RecipeSuggestion]:
    """Compare the inventory with every recipe.

    Each recipe is returned with `can_cook` and the list of missing ingredients.
    Cookable recipes come first, then those with the fewest missing ingredients.
    """
    stock = _stock_levels(_all_items(session))
    ingredients = _ingredients_by_recipe(session)
    suggestions: list[RecipeSuggestion] = []
    for recipe in session.exec(select(Recipe).order_by(Recipe.id)).all():
        recipe_ingredients = ingredients.get(recipe.id, [])
        missing = _find_missing(recipe_ingredients, stock)
        base = _to_recipe_read(recipe, recipe_ingredients)
        suggestions.append(
            RecipeSuggestion(
                **base.model_dump(),
                can_cook=not missing,
                missing_ingredients=missing,
            )
        )
    if only_cookable:
        suggestions = [s for s in suggestions if s.can_cook]
    suggestions.sort(key=lambda s: (not s.can_cook, len(s.missing_ingredients)))
    return suggestions


@app.post("/recipes/{recipe_id}/cook", response_model=CookResult)
def cook_recipe(recipe_id: int, session: Session = Depends(get_session)) -> CookResult:
    """Cook a recipe: deduct its ingredients from the inventory.

    Nothing is changed unless every ingredient is available in sufficient
    quantity (otherwise 400 with the missing ingredients). When an ingredient is
    spread over several inventory rows, the earliest expiry date is used first.
    """
    recipe = session.get(Recipe, recipe_id)
    if recipe is None:
        raise HTTPException(status_code=404, detail="Recipe not found")

    ingredients = _ingredients_by_recipe(session).get(recipe_id, [])
    items = _all_items(session)

    missing = _find_missing(ingredients, _stock_levels(items))
    if missing:
        raise HTTPException(
            status_code=400,
            detail={
                "message": "Not enough ingredients to cook this recipe",
                "missing_ingredients": [m.model_dump() for m in missing],
            },
        )

    for ingredient in ingredients:
        key = _key(ingredient.name, ingredient.unit)
        for item, _, _ in _deduct_fifo(items, key, ingredient.quantity):
            session.add(item)

    session.commit()

    return CookResult(
        recipe_id=recipe_id,
        recipe_name=recipe.name,
        deducted=[
            IngredientRead(name=i.name, quantity=i.quantity, unit=i.unit)
            for i in ingredients
        ],
        inventory=[ItemRead.model_validate(i) for i in _all_items(session)],
    )


# --------------------------------------------------------------------------- #
# Manual reduction (waste / expired / removed / fridge photo)
# --------------------------------------------------------------------------- #


@app.post("/items/reduce", response_model=ReduceResponse)
def reduce_items(
    payload: ReduceRequest, session: Session = Depends(get_session)
) -> ReduceResponse:
    """Reduce inventory quantities manually (thrown away, expired, removed...).

    Products are matched by name + unit (case-insensitive). When a product is
    spread over several inventory rows, the rows with the earliest expiry date
    are reduced first (FIFO), exactly like when cooking. Duplicate lines in the
    request are merged. The request is atomic: if any product is missing or
    its stock is insufficient, nothing is changed and `400` lists what is short.
    """
    # Merge duplicate lines, keeping the first spelling and the request order.
    wanted: dict[tuple[str, str], list[Any]] = {}
    for line in payload.items:
        key = _key(line.name, line.unit)
        if key in wanted:
            wanted[key][2] += line.quantity
        else:
            wanted[key] = [line.name, line.unit, line.quantity]

    items = _all_items(session)
    stock = _stock_levels(items)

    short: list[MissingIngredient] = []
    for key, (name, unit, quantity) in wanted.items():
        available = stock.get(key, 0.0)
        if available + EPS < quantity:
            short.append(
                MissingIngredient(
                    name=name,
                    unit=unit,
                    required=_clean(quantity),
                    available=_clean(available),
                    missing=_clean(quantity - available),
                )
            )
    if short:
        raise HTTPException(
            status_code=400,
            detail={
                "message": "Not enough stock to reduce these items",
                "insufficient_items": [s.model_dump() for s in short],
            },
        )

    results: list[ReduceLineResult] = []
    for key, (name, unit, quantity) in wanted.items():
        adjustments: list[ReduceAdjustment] = []
        for item, previous, new in _deduct_fifo(items, key, quantity):
            session.add(item)
            adjustments.append(
                ReduceAdjustment(
                    item_id=item.id,
                    expiry_date=item.expiry_date,
                    previous_quantity=previous,
                    new_quantity=new,
                    quantity_removed=_clean(previous - new),
                )
            )
        results.append(
            ReduceLineResult(
                name=name,
                unit=unit,
                quantity_reduced=_clean(quantity),
                adjustments=adjustments,
            )
        )

    session.commit()

    return ReduceResponse(
        reason=payload.reason,
        items_reduced=len(results),
        results=results,
        inventory=[ItemRead.model_validate(i) for i in _all_items(session)],
    )
