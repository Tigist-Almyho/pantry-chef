"""HTTP client for the PantryChef backend (EX2).

This module is the ONLY place where the frontend talks to the backend, and it does
so strictly over HTTP. It never touches the SQLite database.

Every failure is reported as a single exception type, :class:`ApiError`, so the UI
can show a helpful message for each situation:

* ``kind == "network"`` / ``"timeout"``: the backend cannot be reached
* ``kind == "http"``: the backend answered with an error (400, 404, 409, 422, ...)
"""

from __future__ import annotations

import os
from datetime import date, datetime
from typing import Any

import httpx

DEFAULT_BACKEND_URL = "http://127.0.0.1:8000"
DEFAULT_TIMEOUT = 10.0


def get_backend_url() -> str:
    """Backend base URL from the BACKEND_URL environment variable (or the default)."""
    value = os.getenv("BACKEND_URL", "").strip().rstrip("/")
    return value or DEFAULT_BACKEND_URL


# --------------------------------------------------------------------------- #
# Errors
# --------------------------------------------------------------------------- #


class ApiError(Exception):
    """Any failure of a backend call."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        detail: Any = None,
        kind: str = "http",
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.detail = detail
        self.kind = kind

    @property
    def is_connection_error(self) -> bool:
        """True when the backend could not be reached at all."""
        return self.kind in ("network", "timeout")

    @property
    def rows(self) -> list[dict[str, Any]]:
        """Structured rows of a 400 error.

        Holds ``detail.insufficient_items`` (POST /items/reduce) or
        ``detail.missing_ingredients`` (POST /recipes/{id}/cook).
        """
        if isinstance(self.detail, dict):
            for key in ("insufficient_items", "missing_ingredients"):
                value = self.detail.get(key)
                if isinstance(value, list):
                    return value
        return []

    @property
    def field_errors(self) -> list[str]:
        """Readable ``field: message`` lines of a 422 validation error."""
        if not isinstance(self.detail, list):
            return []
        lines: list[str] = []
        for entry in self.detail:
            if not isinstance(entry, dict):
                continue
            location = ".".join(str(part) for part in entry.get("loc", []) if part != "body")
            message = str(entry.get("msg", "Invalid value"))
            lines.append(f"{location}: {message}" if location else message)
        return lines

    def __repr__(self) -> str:  # pragma: no cover - debugging helper
        return f"ApiError(kind={self.kind!r}, status_code={self.status_code!r}, message={self.message!r})"


def _describe(status_code: int, detail: Any) -> str:
    """Turn the ``detail`` of a FastAPI error into one readable sentence."""
    if isinstance(detail, str) and detail:
        return detail
    if isinstance(detail, dict) and detail.get("message"):
        return str(detail["message"])
    if isinstance(detail, list) and detail:
        parts = []
        for entry in detail:
            if isinstance(entry, dict):
                location = ".".join(str(p) for p in entry.get("loc", []) if p != "body")
                message = str(entry.get("msg", "Invalid value"))
                parts.append(f"{location}: {message}" if location else message)
        if parts:
            return "; ".join(parts)
    return f"The backend returned HTTP {status_code}."


def _jsonable(value: Any) -> Any:
    """Recursively convert dates to ISO strings so the payload is JSON-serialisable."""
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, dict):
        return {key: _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


# --------------------------------------------------------------------------- #
# Client
# --------------------------------------------------------------------------- #


class PantryClient:
    """Thin, synchronous wrapper around the PantryChef REST API."""

    def __init__(
        self,
        base_url: str | None = None,
        *,
        timeout: float = DEFAULT_TIMEOUT,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.base_url = (base_url or get_backend_url()).strip().rstrip("/")
        self.timeout = timeout
        self._transport = transport  # lets tests plug in httpx.MockTransport

    # ------------------------------ plumbing ------------------------------ #

    def _request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json: Any = None,
    ) -> Any:
        url = f"{self.base_url}{path}"
        try:
            with httpx.Client(timeout=self.timeout, transport=self._transport) as http:
                response = http.request(
                    method,
                    url,
                    params=params,
                    json=_jsonable(json) if json is not None else None,
                )
        except httpx.TimeoutException as exc:
            raise ApiError(
                f"The backend at {self.base_url} did not answer within {self.timeout:g} seconds.",
                kind="timeout",
            ) from exc
        except httpx.RequestError as exc:
            raise ApiError(
                f"Cannot reach the backend at {self.base_url}. Is it running?",
                kind="network",
            ) from exc

        if response.status_code == 204:
            return None

        try:
            body = response.json()
        except ValueError:
            body = None

        if response.is_success:
            if body is None:
                raise ApiError(
                    "The backend returned a response that is not valid JSON.",
                    status_code=response.status_code,
                )
            return body

        detail = body.get("detail") if isinstance(body, dict) else None
        raise ApiError(
            _describe(response.status_code, detail),
            status_code=response.status_code,
            detail=detail,
        )

    # ------------------------------- health ------------------------------- #

    def health(self) -> dict[str, str]:
        return self._request("GET", "/health")

    # ------------------------------- items -------------------------------- #

    def list_items(self, category: str | None = None) -> list[dict[str, Any]]:
        params = {"category": category} if category else None
        return self._request("GET", "/items", params=params)

    def get_item(self, item_id: int) -> dict[str, Any]:
        return self._request("GET", f"/items/{int(item_id)}")

    def create_item(
        self,
        name: str,
        category: str,
        quantity: float,
        unit: str = "units",
        expiry_date: date | str | None = None,
    ) -> dict[str, Any]:
        payload = {
            "name": name,
            "category": category,
            "quantity": quantity,
            "unit": unit,
            "expiry_date": expiry_date,
        }
        return self._request("POST", "/items", json=payload)

    def update_item(self, item_id: int, fields: dict[str, Any]) -> dict[str, Any]:
        """Partial update. ``{"expiry_date": None}`` clears the expiry date."""
        return self._request("PUT", f"/items/{int(item_id)}", json=fields)

    def delete_item(self, item_id: int) -> None:
        self._request("DELETE", f"/items/{int(item_id)}")

    # ------------------------- receipt / reduction ------------------------ #

    def scan_receipt(self, items: list[dict[str, Any]]) -> dict[str, Any]:
        """POST /receipts/scan. Each line: name, category, quantity (> 0), unit?, expiry_date?."""
        return self._request("POST", "/receipts/scan", json={"items": items})

    def reduce_items(
        self, items: list[dict[str, Any]], reason: str = "other"
    ) -> dict[str, Any]:
        """POST /items/reduce. Each line: name, quantity (> 0), unit?."""
        return self._request("POST", "/items/reduce", json={"reason": reason, "items": items})

    # ------------------------------- recipes ------------------------------ #

    def list_recipes(self) -> list[dict[str, Any]]:
        return self._request("GET", "/recipes")

    def suggestions(self, only_cookable: bool = False) -> list[dict[str, Any]]:
        params = {"only_cookable": "true" if only_cookable else "false"}
        return self._request("GET", "/recipes/suggestions", params=params)

    def create_recipe(
        self,
        name: str,
        ingredients: list[dict[str, Any]],
        instructions: str = "",
    ) -> dict[str, Any]:
        payload = {"name": name, "instructions": instructions, "ingredients": ingredients}
        return self._request("POST", "/recipes", json=payload)

    def cook_recipe(self, recipe_id: int) -> dict[str, Any]:
        return self._request("POST", f"/recipes/{int(recipe_id)}/cook")
