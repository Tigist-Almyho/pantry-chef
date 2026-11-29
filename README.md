# PantryChef 🥫

A smart pantry & fridge inventory management backend that **keeps itself up to date**.
Built with **Python 3.14**, **FastAPI**, **SQLModel** and **SQLite**, managed with **uv**.
The backend (EX1) is a REST API; the frontend (EX2) is a **Streamlit** web app that uses it.

---

## Product Vision & Problem Solved

### Why manual inventory apps fail

Most pantry and fridge apps ask the user to do the boring part by hand: type in every
product after shopping, remember to lower the quantity after every meal, and clean up
the list when things run out. That is a chore nobody keeps up for more than a couple of
weeks. Once the data drifts away from what is really in the kitchen, the app stops being
trustworthy, and people stop opening it. Food is then forgotten, expires, and gets thrown
away, and shopping lists are built on guesses.

### How PantryChef automates it

PantryChef removes the manual work from both directions of the inventory flow:

| Direction | Manual apps | PantryChef |
|-----------|-------------|------------|
| **Stock goes up** (after shopping, or a fridge-photo scan) | Type every product by hand | **Receipt / fridge scanning**: a parsed receipt (or the parsed result of a fridge photo) is imported in one call (`POST /receipts/scan`). Existing products are merged (same name and unit, case-insensitive), new ones are created, and expiry dates are updated. |
| **Stock goes down** (while cooking) | Remember to edit quantities | **Cooking a recipe**: one call (`POST /recipes/{id}/cook`) deducts all required ingredients, using the items that expire first. |
| **Stock goes down** (thrown away, expired, taken out) | Edit every row by hand | **Manual reduction**: one call (`POST /items/reduce`) removes the quantities, again using the items that expire first (FIFO), and records the reason. |
| **"What can I make?"** | Guess, or check the fridge | **Recipe suggestions** (`GET /recipes/suggestions`) compare the real inventory with every recipe and show what is cookable now, or exactly what is missing. |

The result: the inventory always reflects reality, with almost no typing.

> **About OCR and image recognition.** The backend does not process images itself.
> `POST /receipts/scan` and `POST /items/reduce` accept *structured JSON*. This keeps the
> backend deterministic and testable without external services, and gives a clean
> integration point: an OCR / AI step (or a mobile app) turns a photo of a receipt or of
> the fridge contents into JSON and sends it to the matching endpoint.

### How the inventory stays in sync

Every change to the stock goes through one of these automatic flows (plus the plain
`/items` CRUD for direct corrections):

| Direction | Trigger | Endpoint | What happens |
|-----------|---------|----------|--------------|
| **Add** | Shopping receipt, or items detected in a fridge photo | `POST /receipts/scan` | Upsert: quantities of existing items are increased, new items are created. |
| **Deduct** | Cooking a recipe | `POST /recipes/{id}/cook` | All ingredients are deducted together, or nothing is (`400`). |
| **Deduct** | Waste, expired food, items removed (manually or detected by a fridge photo) | `POST /items/reduce` | Quantities are deducted together, or nothing is (`400`). |

Both ways of deducting share the same engine: matching by name + unit
(case-insensitive), **FIFO by expiry date** (the earliest expiry is used first, rows without
an expiry date last), quantities never below `0`, and all-or-nothing behaviour.

---

## Project Structure

```
pantry-chef/
├── README.md
├── .gitignore
├── backend/                       # EX1 - FastAPI + SQLModel + SQLite (port 8000)
│   ├── main.py                    # FastAPI app, models, routes and business logic
│   ├── conftest.py                # Shared pytest fixtures (in-memory SQLite)
│   ├── test_main.py               # Tests: health + items CRUD
│   ├── test_pantry_automation.py  # Tests: receipts, recipes, suggestions, cooking
│   ├── test_reduce.py             # Tests: manual reduction (waste / expired / removed)
│   ├── Dockerfile
│   ├── pyproject.toml
│   └── uv.lock
└── frontend/                      # EX2 - Streamlit UI (port 8501)
    ├── app.py                     # Streamlit app: Pantry, Scan, Reduce, Recipes tabs
    ├── api_client.py              # The ONLY code that talks to the backend (HTTP)
    ├── helpers.py                 # Pure helpers: formatting, expiry flags, validation
    ├── pyproject.toml
    ├── uv.lock
    ├── .streamlit/config.toml     # Port 8501, no usage-stats prompt
    └── tests/
        ├── conftest.py            # Starts the real backend on a temp database
        ├── test_helpers.py        # Unit tests for helpers.py (no backend, no Streamlit)
        ├── test_api_client.py     # Unit tests (mocked HTTP, no backend needed)
        ├── test_integration_api.py# api_client against the real backend
        └── test_ui.py             # Streamlit AppTest UI tests against the real backend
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

`uv sync` creates the virtual environment, installs all dependencies (including the dev
group) and generates `uv.lock` on first run.

## Running the Server

```bash
cd backend
uv run uvicorn main:app --reload
```

- API: http://127.0.0.1:8000
- Interactive docs (Swagger UI): http://127.0.0.1:8000/docs

On startup the app creates the SQLite database file (`backend/pantry.db`) and its tables
automatically, and **seeds a few sample recipes if the recipes table is empty**
(Pancakes, Cheese Omelette, Pasta with Tomato Sauce, Simple Vegetable Salad).
To use a different database location, set the `DATABASE_URL` environment variable
(e.g. `sqlite:///./other.db`).

## Running the Tests

```bash
cd backend
uv run pytest -v
```

All tests use a temporary in-memory SQLite database (see `conftest.py`), so the real
database is never touched. The test suite covers every endpoint, including edge cases and
`404` / `409` / `422` / `400` error responses, FIFO deduction and all-or-nothing behaviour.

## Running with Docker

```bash
cd backend
docker build -t pantry-chef .
docker run --rm -p 8000:8000 -v pantry-data:/data pantry-chef
```

The database is stored in the `pantry-data` volume (`/data/pantry.db` inside the
container), so it survives container restarts.

---

## Frontend (EX2 - Streamlit)

A Streamlit web UI for the whole system, in `frontend/`.

**Architecture rules**

- The frontend talks to the backend **strictly over HTTP**. All calls live in
  `frontend/api_client.py`; nothing in `frontend/` opens the SQLite database.
- The backend address comes from the `BACKEND_URL` environment variable
  (default `http://127.0.0.1:8000`).
- Obviously invalid input (empty or too long fields, quantity `<= 0` where the backend requires `> 0`) is rejected in the UI **before** any request is sent; the backend's `422` is still handled.
- Every screen handles **loading** (spinners), **empty** (e.g. empty pantry, no recipes,
  no cookable recipes) and **error** states (backend unreachable, `400` / `404` / `409` /
  `422` responses and invalid form input) with a clear message.

**Screens**

| Tab | Backend endpoints | What you can do |
|-----|-------------------|-----------------|
| Pantry | `GET/POST/PUT/DELETE /items` | List items (optional category filter), add, edit (quantity, expiry date, ...), remove an expiry date ("Remove the expiry date" checkbox sends `null`), delete with confirmation. Expired (🔴) and soon-to-expire (🟠, within 3 days) items are flagged in the table, in the metrics, and in a warning banner. |
| Receipt / fridge scan | `POST /receipts/scan` | Build a list of scanned lines, import it, and see which items were added and which were updated (before / added / now). |
| Reduce stock | `POST /items/reduce` | Reduce stock with a reason (`expired`, `wasted`, `removed`, `other`). Shows the FIFO adjustments, or the `insufficient_items` table on `400`. |
| Recipes | `GET /recipes/suggestions`, `POST /recipes`, `POST /recipes/{id}/cook` | See what you can cook (with an "only cookable" toggle and the missing ingredients), create recipes, and cook one: the pantry and suggestions refresh immediately. |

### Run it (two terminals)

```bash
# Terminal 1 - backend on http://127.0.0.1:8000
cd backend
uv sync
uv run uvicorn main:app --reload

# Terminal 2 - frontend on http://localhost:8501
cd frontend
uv sync
uv run streamlit run app.py --server.port 8501
```

To use a backend on another address:

```bash
# Windows PowerShell
$env:BACKEND_URL = "http://127.0.0.1:9000"
uv run streamlit run app.py --server.port 8501

# macOS / Linux
BACKEND_URL=http://127.0.0.1:9000 uv run streamlit run app.py --server.port 8501
```

### Frontend tests

```bash
cd frontend
uv sync
uv run pytest -v
```

| File | What it checks | Needs the backend? |
|------|----------------|--------------------|
| `tests/test_helpers.py` | Formatting, stock totals, expiry flags and client-side validation rules (the same limits as the backend) | No |
| `tests/test_api_client.py` | Requests sent, error mapping (`400` rows, `404`, `409`, `422` text, timeouts, unreachable backend) with a fake HTTP transport | No |
| `tests/test_integration_api.py` | `api_client` against the real API: item CRUD, receipt upsert, FIFO reduce, scan -> suggest -> cook | Started automatically |
| `tests/test_ui.py` | The real Streamlit app (Streamlit `AppTest`): add / edit / clear expiry / delete item, expiry flags, scan receipt then cook, reduce with FIFO and `400`, create recipe and `409`, client-side validation, empty and error states | Started automatically |

The integration and UI tests start their **own** backend process
(`uv run --project ../backend uvicorn ...`) on a free port with a **temporary SQLite
file**, so your real `backend/pantry.db` is never touched. `uv` must be on the PATH, and the
first run can take a moment while the backend environment is created.

---

## API Endpoints

| Method | Path                       | Description                                                             | Success | Errors             |
|--------|----------------------------|-------------------------------------------------------------------------|---------|--------------------|
| GET    | `/health`                  | Health check → `{"status": "ok"}`                                       | 200     |                    |
| GET    | `/items`                   | List items. Optional `?category=dairy` filter (case-insensitive)        | 200     |                    |
| POST   | `/items`                   | Create an item                                                          | 201     | 422                |
| GET    | `/items/{item_id}`         | Get a single item                                                       | 200     | 404, 422           |
| PUT    | `/items/{item_id}`         | Update an item (send only the fields to change)                         | 200     | 404, 422           |
| DELETE | `/items/{item_id}`         | Delete an item                                                          | 204     | 404, 422           |
| POST   | `/items/reduce`            | Manually reduce quantities (waste, expired, removed), FIFO by expiry    | 200     | 400, 422           |
| POST   | `/receipts/scan`           | Import a parsed receipt (upsert: add new items, merge existing ones)    | 200     | 422                |
| GET    | `/recipes`                 | List all recipes with their ingredients                                 | 200     |                    |
| POST   | `/recipes`                 | Create a recipe                                                         | 201     | 409, 422           |
| GET    | `/recipes/suggestions`     | Compare inventory with recipes. Optional `?only_cookable=true`          | 200     | 422                |
| POST   | `/recipes/{recipe_id}/cook`| Cook a recipe: deduct its ingredients from the inventory                | 200     | 400, 404, 422      |

---

## Data Models & Validation Rules

### Item

| Field         | Type            | Rules                                                        |
|---------------|-----------------|--------------------------------------------------------------|
| `id`          | integer         | Primary key, auto-generated                                  |
| `name`        | string          | Required, 1–100 chars, whitespace is trimmed, not empty      |
| `category`    | string          | Required, 1–50 chars, whitespace is trimmed, not empty       |
| `quantity`    | float           | Required, `>= 0`                                             |
| `unit`        | string          | Optional, defaults to `"units"`, 1–30 chars                  |
| `expiry_date` | date (optional) | Format `YYYY-MM-DD`, may be `null`                           |
| `created_at`  | datetime        | Set automatically on creation (UTC)                          |

`PUT /items/{id}`: only the fields that are sent are changed. Sending `"expiry_date": null`
clears the date; sending `null` for `name`, `category`, `quantity` or `unit` returns `422`.

### Receipt (`POST /receipts/scan` request)

```json
{
  "items": [
    {"name": "Milk", "category": "dairy", "quantity": 2, "unit": "liters", "expiry_date": "2030-01-31"}
  ]
}
```

| Field   | Rules                                                              |
|---------|--------------------------------------------------------------------|
| `items` | Required list with **1 to 500** lines                              |

Each line has the same fields as an Item, with one difference: **`quantity` must be `> 0`**
(a receipt line of zero or negative quantity is invalid). `unit` defaults to `"units"`
and `expiry_date` is optional.

**Upsert rules**

- An item is matched by **name + unit**, trimmed and case-insensitive
  (`"Milk"/"liters"` matches `"  MILK "/"LITERS"`). The same name with a different unit is a
  separate item.
- **Match found:** the scanned quantity is added to the existing quantity. `expiry_date` is
  overwritten only if the receipt line provides one. The existing `category` is kept.
- **No match:** a new item is created.
- Duplicate lines inside one receipt are merged into a single item.
- The receipt is applied atomically: if any line is invalid, the request fails with `422`
  and **nothing** is changed.

**Response (`200`)**

```json
{
  "items_added": 1,
  "items_updated": 1,
  "added":   [{"item": {"...": "full item"}, "quantity_added": 1.5, "previous_quantity": 0}],
  "updated": [{"item": {"...": "full item"}, "quantity_added": 3,   "previous_quantity": 2}]
}
```

### Recipe

`POST /recipes` request:

```json
{
  "name": "Pancakes",
  "instructions": "Mix and fry.",
  "ingredients": [
    {"name": "Flour", "quantity": 200, "unit": "grams"},
    {"name": "Milk",  "quantity": 0.3, "unit": "liters"},
    {"name": "Eggs",  "quantity": 2,   "unit": "units"}
  ]
}
```

| Field          | Rules                                                                              |
|----------------|------------------------------------------------------------------------------------|
| `name`         | Required, 1–100 chars, trimmed. Must be unique (case-insensitive), else `409`      |
| `instructions` | Optional, up to 5000 chars, defaults to `""`                                       |
| `ingredients`  | Required, at least one. No two ingredients may share the same name + unit          |
| ingredient `name`     | Required, 1–100 chars, trimmed                                              |
| ingredient `quantity` | Required, `> 0`                                                             |
| ingredient `unit`     | Required, 1–30 chars, trimmed                                               |

### Recipe suggestions (`GET /recipes/suggestions`)

Every recipe is returned together with:

- `can_cook` – `true` when every ingredient is available in sufficient quantity
- `missing_ingredients` – for each short ingredient: `name`, `unit`, `required`,
  `available`, `missing`

Results are sorted with **cookable recipes first**, then by the fewest missing ingredients.
Use `?only_cookable=true` to return only recipes that can be cooked right now.

How stock is compared: ingredients are matched to inventory by **name + unit**
(case-insensitive). If the same product appears in several inventory rows, their quantities
are summed. A different unit (e.g. recipe needs grams, inventory has kilograms) counts as
missing, since the API does not convert units.

### Cooking (`POST /recipes/{recipe_id}/cook`)

- **Success (`200`)**: all ingredients are deducted and the response contains the recipe,
  the deducted ingredients and the **full updated inventory**.
- If one product is spread over several inventory rows, the rows with the **earliest
  expiry date are used first**; rows without an expiry date are used last.
- Quantities never go below `0`, and items that reach `0` are kept in the inventory.
- **Failure (`400`)**: if any ingredient is missing or insufficient, nothing is deducted and
  the response lists exactly what is missing:

```json
{
  "detail": {
    "message": "Not enough ingredients to cook this recipe",
    "missing_ingredients": [
      {"name": "Eggs", "unit": "units", "required": 3, "available": 1, "missing": 2}
    ]
  }
}
```

- Unknown recipe id → `404`.

### Manual reduction (`POST /items/reduce`)

Use it when food is thrown away, expires, or is taken out of the fridge, including the
parsed result of a fridge photo.

Request:

```json
{
  "reason": "expired",
  "items": [
    {"name": "Milk", "quantity": 1,  "unit": "liters"},
    {"name": "Eggs", "quantity": 2,  "unit": "units"}
  ]
}
```

| Field               | Rules                                                                         |
|---------------------|-------------------------------------------------------------------------------|
| `reason`            | Optional: `wasted`, `expired`, `removed` or `other` (default). Echoed in the response |
| `items`             | Required list with **1 to 500** lines                                         |
| line `name`         | Required, 1–100 chars, trimmed                                                |
| line `quantity`     | Required, **`> 0`**                                                           |
| line `unit`         | Optional, defaults to `"units"`, 1–30 chars                                   |

**How the reduction works**

- A product is matched to the inventory by **name + unit**, trimmed and case-insensitive.
  A different unit does not match (no unit conversion).
- If the product is spread over several inventory rows, the rows with the **earliest
  expiry date are reduced first (FIFO)**. Rows without an expiry date are used last, and
  ties are broken by the lower id. This is the same rule used when cooking.
- Quantities never go below `0`. A row that reaches `0` stays in the inventory.
- Duplicate lines in one request are merged (their quantities are summed).
- **All-or-nothing:** if any product is missing or has less stock than requested, the whole
  request fails with `400` and nothing is changed. Every short product is listed.

**Response (`200`)**

```json
{
  "reason": "expired",
  "items_reduced": 1,
  "results": [
    {
      "name": "Flour",
      "unit": "grams",
      "quantity_reduced": 150,
      "adjustments": [
        {"item_id": 2, "expiry_date": "2030-01-01", "previous_quantity": 100, "new_quantity": 0,  "quantity_removed": 100},
        {"item_id": 1, "expiry_date": "2030-06-01", "previous_quantity": 100, "new_quantity": 50, "quantity_removed": 50}
      ]
    }
  ],
  "inventory": [{"...": "full updated inventory"}]
}
```

`adjustments` shows exactly which inventory rows were reduced and by how much, in the order
they were used. `inventory` is the full updated inventory.

**Insufficient stock (`400`)**

```json
{
  "detail": {
    "message": "Not enough stock to reduce these items",
    "insufficient_items": [
      {"name": "Eggs", "unit": "units", "required": 5, "available": 2, "missing": 3}
    ]
  }
}
```

An invalid body (for example `quantity <= 0`, an empty `items` list, or an unknown
`reason`) returns `422`.

---

## cURL Examples

The examples below use a Bash-style shell. On Windows PowerShell, use `curl.exe` and put
the JSON in a file (`-d "@receipt.json"`), or use Swagger UI at `/docs`.

### 1. Scan a receipt (add stock automatically)

```bash
curl -X POST http://127.0.0.1:8000/receipts/scan \
  -H "Content-Type: application/json" \
  -d '{
    "items": [
      {"name": "Flour", "category": "dry",   "quantity": 500, "unit": "grams"},
      {"name": "Milk",  "category": "dairy", "quantity": 1,   "unit": "liters", "expiry_date": "2030-03-01"},
      {"name": "Eggs",  "category": "dairy", "quantity": 6,   "unit": "units"}
    ]
  }'
```

Scan again with more eggs and the quantities are merged instead of duplicated:

```bash
curl -X POST http://127.0.0.1:8000/receipts/scan \
  -H "Content-Type: application/json" \
  -d '{"items": [{"name": "eggs", "category": "dairy", "quantity": 6, "unit": "units"}]}'
```

### 2. See what you can cook

```bash
# All recipes, with can_cook and missing ingredients
curl http://127.0.0.1:8000/recipes/suggestions

# Only the recipes that can be cooked right now
curl "http://127.0.0.1:8000/recipes/suggestions?only_cookable=true"
```

### 3. Cook a recipe (deduct stock automatically)

```bash
# Replace 1 with the id of a recipe from GET /recipes (1 = Pancakes in the seeded data)
curl -X POST http://127.0.0.1:8000/recipes/1/cook
```

If something is missing, the response is `400` with the list of missing ingredients.

### 4. Reduce stock manually (waste, expired, removed)

```bash
# Two eggs went bad and some flour was thrown away
curl -X POST http://127.0.0.1:8000/items/reduce \
  -H "Content-Type: application/json" \
  -d '{
    "reason": "wasted",
    "items": [
      {"name": "Eggs",  "quantity": 2,   "unit": "units"},
      {"name": "Flour", "quantity": 150, "unit": "grams"}
    ]
  }'
```

If the requested quantity is larger than the stock, the response is `400` and nothing is
changed. Rows with the earliest expiry date are reduced first.

### 5. List and create recipes

```bash
curl http://127.0.0.1:8000/recipes

curl -X POST http://127.0.0.1:8000/recipes \
  -H "Content-Type: application/json" \
  -d '{
    "name": "Buttered Toast",
    "instructions": "Toast the bread and spread the butter.",
    "ingredients": [
      {"name": "Bread",  "quantity": 2,  "unit": "units"},
      {"name": "Butter", "quantity": 10, "unit": "grams"}
    ]
  }'
```

### 6. Inventory CRUD

```bash
# Create
curl -X POST http://127.0.0.1:8000/items \
  -H "Content-Type: application/json" \
  -d '{"name":"Milk","category":"dairy","quantity":2,"unit":"liters","expiry_date":"2030-01-31"}'

# List (optionally filtered by category)
curl http://127.0.0.1:8000/items
curl "http://127.0.0.1:8000/items?category=dairy"

# Read one / update / delete
curl http://127.0.0.1:8000/items/1
curl -X PUT http://127.0.0.1:8000/items/1 \
  -H "Content-Type: application/json" \
  -d '{"quantity": 5.5, "expiry_date": "2031-06-15"}'
curl -X DELETE http://127.0.0.1:8000/items/1
```
