"""Loopback client and synthetic credentials for API tests."""

from functools import partial

from fastapi.testclient import TestClient as ASGIClient

TestClient = partial(ASGIClient, client=("127.0.0.1", 50000))

EXTENSION = "chrome-extension://" + "a" * 32
TAURI = "http://tauri.localhost"
TOKEN = "fixture-" + "s" * 36
AUTH = {"Authorization": "Bearer " + TOKEN}


def remote_config(directory):
    path = directory / "access-token"
    path.write_text(TOKEN + "\n", encoding="ascii")
    return {
        "REPROAGENT_ACCESS_MODE": "remote", "REPROAGENT_API_TOKEN_FILE": str(path),
        "REPROAGENT_ALLOWED_ORIGINS": f"{EXTENSION}, {TAURI},tauri://localhost,https://tauri.localhost",
    }
