"""Shared fixtures.

`backend_url` starts the REAL backend (backend/main.py) as a subprocess on a free
port, with a temporary SQLite file, so the integration and UI tests exercise the
frontend against the genuine HTTP API without touching the real pantry.db.

The backend is started with `uv run --project ../backend uvicorn ...`, so it uses
the backend's own environment and the frontend needs no backend dependencies.
"""

from __future__ import annotations

import os
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from api_client import PantryClient

FRONTEND_DIR = Path(__file__).resolve().parents[1]
BACKEND_DIR = FRONTEND_DIR.parent / "backend"
STARTUP_TIMEOUT = 120  # seconds (the first `uv run` may need to create the venv)


def stop_process_tree(process: subprocess.Popen) -> None:
    """Stop `uv` AND the uvicorn child it started (otherwise the port/DB stay locked)."""
    if process.poll() is not None:
        return
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(process.pid)],
            capture_output=True,
            check=False,
        )
    else:
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGTERM)
        except ProcessLookupError:
            pass
    try:
        process.wait(timeout=10)
    except subprocess.TimeoutExpired:
        process.kill()


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@pytest.fixture(scope="session")
def backend_url(tmp_path_factory):
    if not (BACKEND_DIR / "main.py").exists():
        pytest.skip(f"backend not found at {BACKEND_DIR}")
    if shutil.which("uv") is None:
        pytest.skip("uv is required to start the backend for integration tests")

    port = free_port()
    workdir = tmp_path_factory.mktemp("backend")
    db_file = workdir / "integration.db"
    log_path = workdir / "backend.log"

    env = {**os.environ, "DATABASE_URL": f"sqlite:///{db_file.as_posix()}"}
    env.pop("VIRTUAL_ENV", None)  # let uv use the backend's own environment

    with open(log_path, "w") as log:
        process = subprocess.Popen(
            [
                "uv", "run", "--project", str(BACKEND_DIR),
                "uvicorn", "main:app", "--host", "127.0.0.1", "--port", str(port),
            ],
            cwd=BACKEND_DIR,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            start_new_session=(sys.platform != "win32"),  # own process group, killed as a whole
        )
        url = f"http://127.0.0.1:{port}"
        try:
            deadline = time.monotonic() + STARTUP_TIMEOUT
            while True:
                if process.poll() is not None:
                    pytest.fail(f"backend exited early:\n{log_path.read_text()}")
                try:
                    if httpx.get(f"{url}/health", timeout=1).status_code == 200:
                        break
                except httpx.RequestError:
                    pass
                if time.monotonic() > deadline:
                    pytest.fail(f"backend did not start in time:\n{log_path.read_text()}")
                time.sleep(0.3)
            yield url
        finally:
            stop_process_tree(process)


@pytest.fixture
def api(backend_url) -> PantryClient:
    """A client for the test backend, with an empty pantry at the start of each test.

    Recipes cannot be deleted through the API, so tests that create recipes use unique names.
    """
    client = PantryClient(backend_url)
    for item in client.list_items():
        client.delete_item(item["id"])
    return client
