"""Integration through the real FastAPI routes with two local, non-billable HTTP receivers."""

import asyncio
import json
import os
import threading
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient

from reproagent.api.main import create_app
from reproagent.infrastructure.agent.adapters import AgentBackendError
from reproagent.infrastructure.agent.outbound import OutboundDenied
from reproagent.infrastructure.agent.runtime import model_backend
from reproagent.infrastructure.agent.turns import bind_turn
from reproagent.infrastructure.storage.database import connect

HEADER = "X-ReproAgent-Consent"
SECRET = "synthetic-private-api-key"
ADMIN = "/api/settings"


class CatalogTests(TestCase):
    def setUp(self):
        environment = {k: v for k, v in os.environ.items() if not k.startswith("REPROAGENT_")}
        self.enterContext(patch.dict(os.environ, {**environment, "REPROAGENT_API_MODE": "real",
                                                  "REPROAGENT_REQUEST_LIMIT": "20"}, clear=True))
        self.path = Path(self.enterContext(TemporaryDirectory())) / "test.db"
        self.keys = {}
        vault = self.enterContext(patch("reproagent.infrastructure.agent.settings._vault")).return_value
        vault.get_password.side_effect = lambda _, ref: self.keys[ref]
        vault.set_password.side_effect = lambda _, ref, key: self.keys.update({ref: key})
        vault.delete_password.side_effect = lambda _, ref: self.keys.pop(ref)
        self.client = self.enterContext(TestClient(create_app(self.path, clarify=None), client=("127.0.0.1", 50000)))
        self.calls = []
        self.receiver = self.listen()
        self.second = self.listen()
        self.provider = dict(id="first", name="Gateway", kind="openai-compatible", endpoint=self.receiver,
                             keys=[dict(id="k", name="primary"), dict(id="k2", name="backup")], default_key="k",
                             models=[dict(id="a", upstream="alpha", rate=1000),
                                     dict(id="b", upstream="beta", key_id="k2")])
        self.save(self.provider, {"k": SECRET, "k2": "secondary-key"})
        self.save(dict(id="second", name="Local", kind="openai-compatible", endpoint=self.second,
                       models=[dict(id="c", upstream="gamma")]))
        self.defaults("a", "a")

    def listen(self):
        calls = self.calls

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                calls.append((self.server.server_port, self.path, self.headers.get("Authorization")))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({"data": [{"id": x} for x in ("new", "new", SECRET)]}).encode())

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                name = body["model"]
                calls.append((self.server.server_port, name, self.headers.get("Authorization")))
                truncated = body["messages"][0]["content"] == "fixture incomplete response"
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({
                    "model": name + "-version", "usage": {"total_tokens": 17 if truncated else 11},
                    "choices": [{"message": {"content": '{"questions":["Which version?"]}'},
                                 "finish_reason": "length" if truncated else "stop"}],
                }).encode())

            def log_message(self, *_):
                pass

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=httpd.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        return f"http://127.0.0.1:{httpd.server_port}/v1"

    def catalog(self):
        return self.client.get(ADMIN + "/model-catalog").json()["catalog"]

    def save(self, p, keys=None, status=200):
        result = self.client.put(ADMIN + "/providers/" + p["id"], json={
            "expected_revision": self.catalog()["revision"], "provider": p, "replacements": keys or {},
        })
        self.assertNotIn(SECRET, result.text)
        self.assertEqual(result.status_code, status, result.text)
        return result

    def defaults(self, research, execution):
        resp = self.client.put(ADMIN + "/model-defaults", json={
            "expected_revision": self.catalog()["revision"], "research": research, "execution": execution,
        })
        self.assertEqual(resp.status_code, 200, resp.text)

    def create(self, **body):
        challenge = self.client.post("/api/tasks", json=body)
        self.assertEqual(challenge.status_code, 403, challenge.text)
        resp = self.client.post("/api/tasks", json=body, headers={HEADER: challenge.json()["detail"]["scope"]})
        self.assertEqual(resp.status_code, 201, resp.text)
        return "/api/tasks/" + resp.json()["id"]

    def change(self, path, role, model, command=None, status=200):
        url = path + "/model-selection"
        options = self.client.get(url).json()
        target = next(m for m in options["models"] if m["id"] == model)["targets"][role]
        payload = dict(role=role, model_id=model, expected_selection_revision=options["revision"],
                       command_id=command or uuid4().hex)
        self.assertEqual(self.client.put(url, json=payload).status_code, 403)
        resp = self.client.put(url, json=payload, headers={HEADER: target["scope"]})
        self.assertEqual(resp.status_code, status, resp.text)
        self.assertEqual(self.client.put(url, json=payload, headers={HEADER: target["scope"]}).json(), resp.json())
        return resp.json()

    def test_existing_tasks_defaults_billing_and_independent_turns(self):
        a, b = self.create(), self.create()
        task_id = a.split("/")[-1]
        before = self.client.get(a + "/consent").json()
        turn = bind_turn(self.path, task_id, "research", model_backend)
        self.defaults("c", "b")
        self.assertEqual(self.client.get(a + "/consent").json(), before)
        self.assertEqual(self.client.get(self.create() + "/model-selection").json()["selected"]["research"], "c")
        first = self.change(a, "research", "b")
        self.assertEqual(first["selected"], dict(research="b", execution="a"))
        second = self.change(a, "research", "c")
        self.assertEqual(len(second["history"]), 2)
        self.assertEqual(self.client.get(a + "/consent").json()["used"], 0)
        self.assertFalse(self.calls)
        asyncio.run(turn.run("finish the previous round"))
        asyncio.run(turn.run("retry within that round"))
        self.assertEqual(self.client.post(a + "/messages", json={"text": "continue"}).status_code, 201)
        self.assertEqual(self.change(a, "execution", "b")["selected"], dict(research="c", execution="b"))
        asyncio.run(bind_turn(self.path, task_id, "execution", model_backend).run("repair"))
        self.assertEqual(self.client.get(a + "/consent").json()["used"], 4)
        self.assertEqual(self.client.get(b + "/model-selection").json()["selected"], dict(research="a", execution="a"))
        self.assertEqual([(m, k) for _, m, k in self.calls], [
            ("alpha", "Bearer " + SECRET), ("alpha", "Bearer " + SECRET),
            ("gamma", None), ("beta", "Bearer secondary-key"),
        ])
        charges = self.client.get(a + "/budget").json()["charges"]
        self.assertEqual([c["model_info"]["selection_revision"] for c in charges], [1, 1, 3, 4])
        self.assertEqual(charges[-1]["model_info"]["reported_model"], "beta-version")
        self.assertEqual(charges[0]["amounts"]["cost_usd_micros"], 11)
        self.assertIsNone(charges[-1]["amounts"]["cost_usd_micros"])
        events = self.client.get(a + "/events").json()["items"]
        self.assertEqual(len([e for e in events if e["type"] == "model.changed"]), 3)
        with TestClient(create_app(self.path, clarify=None), client=("127.0.0.1", 50000)) as restarted:
            self.assertEqual(restarted.get(a + "/model-selection").json()["selected"]["execution"], "b")

    def test_switch_replay_and_retry_keep_distinct_actual_charges_without_known_price(self):
        task = self.create()
        task_id = task.split("/")[-1]
        switched = self.change(task, "execution", "b", command="switch-fixture")
        self.assertEqual(switched["selected"], {"research": "a", "execution": "b"})
        self.assertEqual(self.calls, [])

        turn = bind_turn(self.path, task_id, "execution", model_backend)
        with self.assertRaises(AgentBackendError) as failure:
            asyncio.run(turn.run("fixture incomplete response"))
        self.assertEqual(failure.exception.total_tokens, 17)
        asyncio.run(turn.run("fixture successful retry"))
        self.assertEqual([(model, key) for _, model, key in self.calls], [
            ("beta", "Bearer secondary-key"), ("beta", "Bearer secondary-key"),
        ])

        response = self.client.get(task + "/budget")
        self.assertNotIn("secondary-key", response.text)
        budget = response.json()
        charges = budget["charges"]
        self.assertEqual(budget["used"]["tokens"], 28)
        self.assertEqual(budget["reserved"]["tokens"], 0)
        self.assertIsNone(budget["used"]["cost_usd_micros"])
        self.assertEqual(len({charge["operation_id"] for charge in charges}), 2)
        self.assertEqual([charge["amounts"]["tokens"] for charge in charges], [17, 11])
        for charge in charges:
            self.assertEqual((charge["status"], charge["measurement"]), ("settled", "actual"))
            self.assertEqual(charge["model_info"]["role"], "execution")
            self.assertEqual(charge["model_info"]["selection_revision"], switched["revision"])
            self.assertIsNone(charge["amounts"]["cost_usd_micros"])
        self.assertEqual(self.client.get(task + "/consent").json()["used"], 2)
        events = self.client.get(task + "/events")
        self.assertNotIn("secondary-key", events.text)
        self.assertEqual(sum(row["type"] == "model.changed" for row in events.json()["items"]), 1)

    def test_rotation_revokes_both_roles_and_repair_is_explicit(self):
        a = self.create()
        turn = bind_turn(self.path, a.split("/")[-1], "research", model_backend)
        self.save(self.provider, {"k": "rotated-secret"})
        self.assertNotIn(SECRET, self.keys.values())
        with self.assertRaises(OutboundDenied):
            asyncio.run(turn.run("do not send"))
        self.assertEqual(self.client.get(a + "/consent").json()["state"], "mismatch")
        self.change(a, "research", "a")
        self.assertEqual(self.client.post(a + "/messages", json={"text": "blocked"}).status_code, 403)
        self.change(a, "execution", "c")
        self.assertEqual(self.client.post(a + "/messages", json={"text": "ok"}).status_code, 201)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0][-1], "Bearer rotated-secret")

    def test_draft_override_one_shot_discovery_and_secret_isolation(self):
        task = self.create(prompt="start", model_selection={"research": "b"})
        self.assertEqual(self.calls[-1][1], "beta")
        url = ADMIN + "/providers/first/discover"
        body = {"expected_revision": self.catalog()["revision"]}
        challenge = self.client.post(url, json=body)
        self.assertEqual(challenge.status_code, 403)
        headers = {HEADER: challenge.json()["detail"]["scope"]}
        self.assertEqual(self.client.post(url, json=body, headers=headers).json()["models"], ["new"])
        self.assertEqual(self.client.post(url, json=body, headers=headers).status_code, 403)
        self.assertEqual(self.calls[-1][1], "/v1/models")
        self.assertEqual(self.client.get(task + "/consent").json()["used"], 1)
        self.save({**self.provider, "endpoint": self.receiver + "/changed"}, status=422)
        self.save({**self.provider, "endpoint": "https://example.org/?secret=" + SECRET}, status=422)
        self.save({**self.provider, "models": []}, status=409)
        for url in [ADMIN + "/model-catalog", task + "/model-selection", task + "/budget", task + "/events"]:
            self.assertNotIn(SECRET, self.client.get(url).text)
        for file in self.path.parent.rglob("*"):
            if file.is_file():
                self.assertNotIn(SECRET.encode(), file.read_bytes())

    def test_only_local_clients_manage_connections_and_remote_options_are_redacted(self):
        with TestClient(create_app(self.path, clarify=None), client=("192.0.2.3", 51000)) as remote:
            self.assertEqual(remote.get(ADMIN + "/model-catalog").status_code, 403)
            self.assertEqual(remote.get(ADMIN + "/models/research").status_code, 403)
            self.assertEqual(remote.put(ADMIN + "/providers/first", json={}).status_code, 403)
            response = remote.get("/api/model-options")
            self.assertEqual(response.status_code, 200)
            self.assertNotIn(self.receiver, response.text)
            self.assertNotIn(SECRET, response.text)
            self.assertNotIn("default_key", response.text)
            self.assertEqual(response.json()["selected"]["research"], "a")

    def test_switch_scope_becomes_invalid_when_credential_is_rotated(self):
        task = self.create()
        url = task + "/model-selection"
        option = self.client.get(url).json()["models"][1]
        self.save(self.provider, {"k2": "replacement"})
        response = self.client.put(url, headers={HEADER: option["targets"]["research"]["scope"]}, json={
            "role": "research", "model_id": "b", "command_id": "old-target", "expected_selection_revision": 1,
        })
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.get(url).json()["revision"], 1)
        self.assertEqual(self.client.get(task + "/consent").json()["state"], "active")
        self.assertFalse(self.calls)

    def test_stale_cross_task_and_cross_role_choices_are_denied(self):
        a, b = self.create(), self.create()
        url = a + "/model-selection"
        option = self.client.get(url).json()["models"][1]
        headers = {HEADER: option["targets"]["research"]["scope"]}
        cmd = dict(role="research", model_id="b", command_id="example", expected_selection_revision=1)
        self.assertEqual(self.client.put(b + "/model-selection", json=cmd, headers=headers).status_code, 403)
        self.assertEqual(self.client.put(url, json={**cmd, "role": "execution"}, headers=headers).status_code, 403)
        self.change(a, "research", "c")
        self.assertEqual(self.client.put(url, json=cmd, headers=headers).status_code, 409)
        self.assertFalse(self.calls)

    def test_legacy_grant_is_pinned_before_default_edit(self):
        path = self.path.with_name("legacy.db")
        with (patch.dict(os.environ, {"REPROAGENT_MODEL_BACKEND": "openai-compatible",
                                      "REPROAGENT_MODEL": "old", "REPROAGENT_MODEL_BASE_URL": self.receiver}),
              TestClient(create_app(path, clarify=None), client=("127.0.0.1", 50000)) as client):
            challenge = client.post("/api/tasks", json={}).json()["detail"]
            created = client.post("/api/tasks", json={}, headers={HEADER: challenge["scope"]}).json()
            task = "/api/tasks/" + created["id"]
            with closing(connect(path)) as db:
                db.execute("UPDATE settings SET value_json=json_remove(value_json,'$.bindings','$.catalog_scope',"
                           "'$.revision') WHERE key=?", ("outbound:" + created["id"],))
            changed = client.put(ADMIN + "/model-defaults", json={
                "expected_revision": 1, "research": "legacy-execution-model", "execution": "legacy-execution-model",
            })
            self.assertEqual(changed.status_code, 200)
            self.assertEqual(client.get(task + "/model-selection").json()["selected"]["research"],
                             "legacy-research-model")
            self.assertEqual(client.get(task + "/consent").json()["state"], "active")
            self.assertEqual(client.post(task + "/messages", json={"text": "hi"}).status_code, 201)
            self.assertEqual(self.calls[-1][1], "old")
