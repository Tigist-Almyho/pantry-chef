"""PantryChef - a smart pantry & fridge inventory backend (EX1)."""

import os
from collections.abc import Iterator
from contextlib import asynccontextmanager
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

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
# App
# --------------------------------------------------------------------------- #


@asynccontextmanager
async def lifespan(_: FastAPI):
    create_db_and_tables()
    yield


app = FastAPI(
    title="PantryChef API",
    description="Smart pantry and fridge inventory management.",
    version="1.0.0",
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
