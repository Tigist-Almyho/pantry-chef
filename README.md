# PantryChef 🥫

A smart pantry & fridge inventory management backend.
Built with **Python 3.14**, **FastAPI**, **SQLModel** and **SQLite**, managed with **uv**.

## Project Structure

```
pantry-chef/
├── README.md
├── .gitignore
└── backend/
    ├── main.py          # FastAPI app, models and routes
    ├── test_main.py     # pytest test-suite (in-memory SQLite)
    ├── Dockerfile
    ├── pyproject.toml
    └── uv.lock
```

## Prerequisites

- [uv](https://docs.astral.sh/uv/) installed
- Python 3.14 (uv can install it automatically)
- Docker (optional)

## Installation

```bash
cd backend
uv python install 3.14
uv sync
```

## Running the Server

```bash
cd backend
uv run uvicorn main:app --reload
```

- API: http://127.0.0.1:8000
- Interactive docs (Swagger UI): http://127.0.0.1:8000/docs

The SQLite database file (`backend/pantry.db`) is created automatically on first run.
To use a different location, set the `DATABASE_URL` environment variable
(e.g. `sqlite:///./other.db`).

## Running the Tests

```bash
cd backend
uv run pytest -v
```

Tests use a temporary in-memory SQLite database, so the real database is never touched.

## Running with Docker

```bash
cd backend
docker build -t pantry-chef .
docker run --rm -p 8000:8000 -v pantry-data:/data pantry-chef
```

## API Endpoints

| Method | Path               | Description                                          | Success | Errors   |
|--------|--------------------|------------------------------------------------------|---------|----------|
| GET    | `/health`          | Health check → `{"status": "ok"}`                    | 200     |          |
| GET    | `/items`           | List items. Optional `?category=dairy` filter        | 200     |          |
| POST   | `/items`           | Create an item                                       | 201     | 422      |
| GET    | `/items/{item_id}` | Get a single item                                    | 200     | 404, 422 |
| PUT    | `/items/{item_id}` | Update an item (send only the fields to change)      | 200     | 404, 422 |
| DELETE | `/items/{item_id}` | Delete an item                                       | 204     | 404, 422 |

### Item model

| Field         | Type            | Rules                                  |
|---------------|-----------------|----------------------------------------|
| `id`          | integer         | Primary key, auto-generated            |
| `name`        | string          | Required, not empty                    |
| `category`    | string          | Required, not empty                    |
| `quantity`    | float           | Required, `>= 0`                       |
| `unit`        | string          | Optional, defaults to `"units"`        |
| `expiry_date` | date (optional) | Format `YYYY-MM-DD`                    |
| `created_at`  | datetime        | Set automatically on creation          |

### Example

```bash
curl -X POST http://127.0.0.1:8000/items \
  -H "Content-Type: application/json" \
  -d '{"name":"Milk","category":"dairy","quantity":2,"unit":"liters","expiry_date":"2030-01-31"}'

curl "http://127.0.0.1:8000/items?category=dairy"
```
