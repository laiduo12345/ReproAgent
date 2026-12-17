"""Run a consent and metering smoke test with real, host-configured Codex models."""

import argparse
import asyncio
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

from reproagent.api.main import create_app
from reproagent.infrastructure.agent.runtime import model_backend
from reproagent.infrastructure.agent.turns import bind_turn


HEADER = "X-ReproAgent-Consent"


def require(response, status):
    if response.status_code != status:
        raise RuntimeError(f"{response.request.method} {response.request.url.path.split('/')[-1]}: {response.status_code}")
    return response.json()


def run(database, base, research, execution):
    with TestClient(create_app(database, clarify=None), client=("127.0.0.1", 50000)) as client:
        def get(path):
            return require(client.get(path), 200)

        def revision():
            return get("/api/settings/model-catalog")["catalog"]["revision"]

        require(client.put("/api/settings/providers/cli", json={
            "expected_revision": revision(), "replacements": {},
            "provider": {"id": "cli", "name": "Codex CLI", "kind": "codex", "endpoint": "", "models": [
                {"id": "base", "upstream": base}, {"id": "research", "upstream": research},
                {"id": "execution", "upstream": execution},
            ]},
        }), 200)
        require(client.put("/api/settings/model-defaults", json={
            "expected_revision": revision(), "research": "base", "execution": "base",
        }), 200)
        defaults = get("/api/settings/defaults")
        require(client.put("/api/settings/defaults", json={
            "expected_revision": defaults["revision"],
            "budget": {**defaults["budget"], "max_tokens": 150_000, "max_cost_usd_micros": None},
        }), 200)
        consent = require(client.post("/api/tasks", json={}), 403)["detail"]["scope"]
        task = require(client.post("/api/tasks", json={}, headers={HEADER: consent}), 201)
        route = "/api/tasks/" + task["id"]
        selection = route + "/model-selection"

        def clarify(text):
            require(client.post(route + "/messages", json={"text": text}), 201)

        clarify("Synthetic reproduction. Input is 2 + 2; expected 4, actual 5.")
        for role in ("research", "execution"):
            options = get(selection)
            scope = next(model["targets"][role]["scope"] for model in options["models"] if model["id"] == role)
            body = {"role": role, "model_id": role, "expected_selection_revision": options["revision"],
                    "command_id": "m3-change-" + role}
            before = get(route + "/budget")["used"]
            require(client.put(selection, json=body, headers={HEADER: consent}), 403)
            changed = require(client.put(selection, json=body, headers={HEADER: scope}), 200)
            assert changed["selected"] == {**options["selected"], role: role}
            assert require(client.put(selection, json=body, headers={HEADER: scope}), 200) == changed
            assert get(route + "/budget")["used"] == before
            if role == "research":
                clarify("The public synthetic input is 2 + 2. Extract only the supplied facts.")
            else:
                turn = bind_turn(database, task["id"], role, model_backend)
                result = asyncio.run(turn.run("Reply with READY only for a synthetic execution-role validation."))
                assert result.text

        budget = get(route + "/budget")
        rows = [line for line in budget["charges"] if line["category"] == "model"]
        assert len(rows) == len({row["operation_id"] for row in rows}) == 3
        assert budget["reserved"]["tokens"] == 0
        assert [row["model_info"]["model"] for row in rows] == [base, research, execution]
        assert all(row["status"] == "settled" and row["amounts"]["tokens"] > 0 for row in rows)
        assert all(row["amounts"]["cost_usd_micros"] is None for row in rows)
        messages = get(route + "/messages")
        assert any("Input is 2 + 2" in message["text"] for message in messages)
        return [{"model": row["model_info"]["model"], "role": row["model_info"]["role"],
                 "tokens": row["amounts"]["tokens"], "elapsed_ms": row["elapsed_ms"],
                 "cost_usd_micros": row["amounts"]["cost_usd_micros"]} for row in rows]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--research", required=True)
    parser.add_argument("--execution", required=True)
    parser.add_argument("--allow-outbound", action="store_true",
                        help="Authorize sending fixed synthetic prompts to the selected host Codex models.")
    args = parser.parse_args()
    if not args.allow_outbound:
        parser.error("The smoke test sends fixed synthetic prompts to Codex. Confirm with --allow-outbound.")

    os.environ["REPROAGENT_API_MODE"] = "real"
    os.environ["REPROAGENT_REQUEST_LIMIT"] = "10"
    previous = Path.cwd()
    with TemporaryDirectory(prefix="reproagent-model-switch-") as folder:
        os.chdir(folder)
        try:
            rows = run(Path(folder) / "runtime.db", args.base, args.research, args.execution)
        finally:
            os.chdir(previous)
    print(json.dumps(rows, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
