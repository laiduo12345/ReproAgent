"""Integration through the real FastAPI routes with two local, non-billable HTTP receivers."""

import httpx
import asyncio
import json
import os
import socket
import threading
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from uuid import uuid4

from fastapi.testclient import TestClient
from keyring.errors import KeyringLocked, NoKeyringError

from wait_clarification import settled

from reproagent.api.main import create_app
from reproagent.infrastructure.agent.outbound import OutboundDenied
from reproagent.infrastructure.agent.windows_vault import BridgeUnavailable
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
        self.vault = vault = self.enterContext(patch("reproagent.infrastructure.agent.settings._vault")).return_value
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
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps({
                    "model": name + "-version", "usage": {"total_tokens": 11},
                    "choices": [{"message": {"tool_calls": [{
                        "id": "clarify", "type": "function", "function": {
                            "name": "submit_clarification", "arguments": '{"questions":["Which version?"]}',
                        },
                    }]} if body.get("tools") else {"content": '{"questions":["Which version?"]}'}}],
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
        resp = self.client.post("/api/tasks", json=body)
        self.assertEqual(resp.status_code, 201, resp.text)
        settled(self.client, "/api/tasks/" + resp.json()["id"])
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

    def test_context_policy_per_model_round_trip_and_invalid_thresholds(self):
        provider = next(p for p in self.catalog()["providers"] if p["id"] == "first")
        model = provider["models"][0]
        model["context"] = {"context_window_tokens": 64000, "retain_reasoning_content": True}
        self.save(provider)
        saved = next(p for p in self.catalog()["providers"] if p["id"] == "first")["models"]
        self.assertEqual(saved[0]["context"]["context_window_tokens"], 64000)
        self.assertEqual(saved[0]["context"]["effective_context_window_percent"], 95)
        self.assertTrue(saved[0]["context"]["retain_reasoning_content"])
        self.assertIsNone(saved[1].get("context"))
        model["context"]["micro_compact_trigger_percent"] = 95
        self.save(provider, status=422)

    def test_credential_errors_are_distinct_redacted_and_do_not_commit(self):
        revision = self.catalog()["revision"]
        url = ADMIN + "/providers/first/test"
        body = {"expected_revision": revision, "model_id": "a"}
        for exception, code in (
            (NoKeyringError, "credential_unavailable"),
            (KeyringLocked, "credential_store_locked"),
            (PermissionError, "credential_access_denied"),
            (BridgeUnavailable, "credential_bridge_unavailable"),
            (OSError, "credential_write_failed"),
        ):
            with self.subTest(code=code), patch.object(self.vault, "set_password", side_effect=exception(SECRET)):
                result = self.save(self.provider, {"k": "replacement"}, status=503)
                self.assertEqual(result.json()["detail"]["code"], code)
                self.assertEqual(result.headers["cache-control"], "no-store")
                self.assertEqual(self.catalog()["revision"], revision)
                self.assertIn(SECRET, self.keys.values())
        with patch.object(self.vault, "get_password", side_effect=OSError(SECRET)):
            result = self.client.post(url, json=body)
            self.assertEqual(result.status_code, 503)
            self.assertEqual(result.json()["detail"]["code"], "credential_read_failed")
            self.assertNotIn(SECRET, result.text)
        with patch.object(self.vault, "get_password", return_value=None):
            result = self.client.post(url, json=body)
            self.assertEqual(result.json()["detail"]["code"], "credential_missing")
            task = self.create(prompt="initial")
            self.assertIn("找不到已保存", self.client.get(task + "/messages").text)
            result = self.client.post(task + "/messages", json={"text": "retry"})
            self.assertEqual(result.status_code, 201)
            settled(self.client, task)
            self.assertIn("找不到已保存", self.client.get(task + "/messages").json()[-1]["text"])
            self.assertEqual(self.client.get(task + "/consent").json()["used"], 0)
        self.assertFalse(self.calls)

    def test_retired_provider_is_hidden_without_redirecting_existing_tasks(self):
        active = self.create()
        self.defaults("a", "c")
        retired = self.create()
        before = self.catalog()
        with closing(connect(self.path)) as db:
            raw, = db.execute("SELECT value_json FROM settings WHERE key='model-catalog'").fetchone()
            data = json.loads(raw)
            provider = next(p for p in data["catalog"]["providers"] if p["id"] == "second")
            provider.update(kind="codex", endpoint="")
            provider["models"][0]["upstream"] = ""
            db.execute("UPDATE settings SET value_json=? WHERE key='model-catalog'", (json.dumps(data),))
            db.commit()

        catalog = self.catalog()
        self.assertEqual(catalog["defaults"], {"research": "a", "execution": None})
        self.assertEqual(catalog["providers"], [before["providers"][0]])
        self.assertEqual(self.client.get(active + "/consent").json()["state"], "active")
        self.assertEqual(self.client.get(retired + "/model-selection").json()["valid"],
                         {"research": True, "execution": False})
        self.assertEqual(self.client.post(retired + "/messages", json={"text": "retry"}).status_code, 403)
        self.save(provider, status=422)
        self.defaults("a", "b")
        self.assertFalse(self.client.get(retired + "/model-selection").json()["valid"]["execution"])
        self.assertTrue(self.change(retired, "execution", "b")["valid"]["execution"])
        self.assertEqual(self.calls, [])

    def test_missing_store_leaves_anonymous_connections_available(self):
        with patch("reproagent.infrastructure.agent.settings._vault", side_effect=NoKeyringError(SECRET)):
            result = self.client.get(ADMIN + "/model-catalog")
            self.assertEqual(result.status_code, 200)
            self.assertIsNone(result.json()["credential_store"])
            self.assertIn("Secret Service", result.json()["credential_issue"])
            self.assertNotIn(SECRET, result.text)
            body = {"expected_revision": result.json()["catalog"]["revision"], "model_id": "c"}
            response = self.client.post(ADMIN + "/providers/second/test", json=body)
            self.assertEqual(response.json()["result"], "connected")
            self.assertEqual([call[1:] for call in self.calls], [("gamma", None)])

    def test_environment_credentials_are_checked_only_when_used(self):
        path = self.path.with_name("env.db")
        env = dict(REPROAGENT_MODEL_BACKEND="openai-compatible", REPROAGENT_MODEL_BASE_URL=self.receiver,
                   REPROAGENT_MODEL_API_KEY=SECRET, REPROAGENT_MODEL="local")
        with (patch.dict(os.environ, env),
              TestClient(create_app(path, clarify=None), client=("127.0.0.1", 50000)) as client):
            result = client.put(ADMIN + "/model-defaults", json={
                "expected_revision": 1, "research": "legacy-research-model", "execution": "legacy-research-model",
            })
            self.assertEqual(result.status_code, 200)
            for change, code in (
                ({"REPROAGENT_MODEL_API_KEY": ""}, "credential_env_missing"),
                ({"REPROAGENT_MODEL_BASE_URL": self.second}, "credential_env_mismatch"),
                ({"REPROAGENT_MODEL_BACKEND": ""}, "credential_env_invalid"),
            ):
                with self.subTest(code=code), patch.dict(os.environ, change):
                    self.assertEqual(client.get(ADMIN + "/models/research").status_code, 200)
                    response = client.post(ADMIN + "/providers/legacy-research/discover", json={"expected_revision": 2})
                    self.assertEqual(response.status_code, 503)
                    self.assertEqual(response.json()["detail"]["code"], code)
                    self.assertNotIn(SECRET, response.text)
            self.assertFalse(self.calls)

    def test_http_model_on_another_host_supports_discovery_probe_and_task(self):
        # Map the fixture hostname to this test's listener without leaving the machine.
        lookup = socket.getaddrinfo
        def local_fixture(host, *args, **kwargs):
            self.assertIn(host, ("model.invalid", b"model.invalid"))
            return lookup("127.0.0.1", *args, **kwargs)

        endpoint = self.receiver.replace("127.0.0.1", "model.invalid")
        self.save({**self.provider, "endpoint": endpoint}, status=422)  # May not reuse keys across hosts.
        self.save({**self.provider, "endpoint": endpoint}, {"k": SECRET, "k2": "secondary-key"})
        body = {"expected_revision": self.catalog()["revision"]}
        url = ADMIN + "/providers/first"
        with patch.dict(os.environ, REPROAGENT_MODEL_PROXY=""), patch("socket.getaddrinfo", local_fixture):
            discovered = self.client.post(url + "/discover", json=body)
            self.assertEqual(discovered.json(), {"result": "connected", "models": ["new"]})
            checked = self.client.post(url + "/test", json={**body, "model_id": "a"})
            self.assertEqual(checked.json()["result"], "connected")
            self.create(prompt="start")
        self.assertEqual([call[1] for call in self.calls], ["/v1/models", "alpha", "alpha"])

    def test_probe_and_discovery_distinguish_provider_failures_from_host_errors(self):
        for op in ("test", "discover"):
            url = ADMIN + "/providers/first/" + op
            body = {"expected_revision": self.catalog()["revision"]}
            if op == "test":
                body["model_id"] = "a"
            for reason, code in ((401, "auth_failed"), (403, "access_denied"), (429, "rate_limited"),
                                 (404, "endpoint_not_found"), (httpx.ReadTimeout("timeout"), "timeout"),
                                 (httpx.ConnectError("CERTIFICATE_VERIFY_FAILED"), "tls_failed")):
                transport = ("httpx.AsyncHTTPTransport.handle_async_request" if op == "test"
                             else "httpx.HTTPTransport.handle_request")
                with self.subTest(operation=op, code=code), patch(transport) as send:
                    if isinstance(reason, int):
                        send.return_value = httpx.Response(reason, content=SECRET.encode())
                    else:
                        send.side_effect = reason
                    response = self.client.post(url, json=body)
                    send.assert_called_once()
                    self.assertEqual(response.json()["result"], code)
                    self.assertNotIn(SECRET, response.text)

    def test_first_send_pins_selected_and_default_targets_without_a_challenge(self):
        def fingerprints():
            options = self.client.get("/api/model-options").json()
            models = {m["id"]: m for m in options["models"]}
            return {r: models[m]["targets"][r]["fingerprint"] for r, m in
                    (("research", "b"), ("execution", options["selected"]["execution"]))}

        body = {"prompt": "first", "model_selection": {"research": "b"},
                "expected_model_fingerprints": fingerprints()}
        self.defaults("a", "c")
        stale = self.client.post("/api/tasks", json=body)
        self.assertEqual(stale.status_code, 409)
        self.assertEqual(stale.json()["detail"]["code"], "model_revision_conflict")
        body["expected_model_fingerprints"] = fingerprints()
        self.save(self.provider, {"k2": "rotated-key"})
        self.assertEqual(self.client.post("/api/tasks", json=body).status_code, 409)
        self.assertEqual(self.client.get("/api/tasks").json(), [])
        self.assertFalse(self.calls)
        body["expected_model_fingerprints"] = fingerprints()
        task = self.create(**body)
        self.assertEqual([call[1:] for call in self.calls], [("beta", "Bearer rotated-key")])
        self.assertEqual(self.client.get(task + "/model-selection").json()["selected"],
                         {"research": "b", "execution": "c"})
        self.assertEqual(self.client.get(task + "/consent").json()["used"], 1)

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
        settled(self.client, a)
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
        settled(self.client, a)
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.calls[0][-1], "Bearer rotated-secret")

    def test_draft_override_one_shot_discovery_and_secret_isolation(self):
        task = self.create(prompt="start", model_selection={"research": "b"})
        self.assertEqual(self.calls[-1][1], "beta")
        url = ADMIN + "/providers/first/discover"
        body = {"expected_revision": self.catalog()["revision"]}
        result = self.client.post(url, json=body)
        self.assertEqual(result.json(), {"result": "connected", "models": ["new"]})
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.calls[-1][1:], ("/v1/models", "Bearer " + SECRET))
        self.assertEqual(self.client.get(task + "/consent").json()["used"], 1)
        self.save({**self.provider, "endpoint": self.receiver + "/changed"}, status=422)
        self.save({**self.provider, "endpoint": "https://example.org/?secret=" + SECRET}, status=422)
        self.save({**self.provider, "models": []}, status=409)
        for url in [ADMIN + "/model-catalog", task + "/model-selection", task + "/budget", task + "/events"]:
            self.assertNotIn(SECRET, self.client.get(url).text)
        for file in self.path.parent.rglob("*"):
            if file.is_file():
                self.assertNotIn(SECRET.encode(), file.read_bytes())

    def test_probes_reject_stale_offline_and_remote_requests_before_contacting_the_provider(self):
        revision = self.catalog()["revision"]
        with (TestClient(create_app(self.path), client=("127.0.0.1", 50000)) as offline,
              TestClient(create_app(self.path, clarify=None), client=("192.0.2.3", 51000)) as remote):
            for op, fields in (("test", {"model_id": "a"}), ("discover", {})):
                url = ADMIN + "/providers/first/" + op
                for client in (offline, remote):
                    response = client.post(url, json={"expected_revision": revision, **fields})
                    self.assertEqual(response.status_code, 403)
                    expected = "access_denied" if client is remote else "outbound_denied"
                    self.assertEqual(response.json()["detail"]["code"], expected)
                stale = self.client.post(url, json={"expected_revision": revision - 1, **fields})
                self.assertEqual(stale.status_code, 409)
        self.assertFalse(self.calls)

    def test_anonymous_development_instance_denies_all_remote_catalog_access(self):
        with TestClient(create_app(self.path, clarify=None), client=("192.0.2.3", 51000)) as remote:
            self.assertEqual(remote.get(ADMIN + "/model-catalog").status_code, 403)
            self.assertEqual(remote.get(ADMIN + "/models/research").status_code, 403)
            self.assertEqual(remote.put(ADMIN + "/providers/first", json={}).status_code, 403)
            self.assertEqual(remote.get("/api/model-options").status_code, 403)
        response = self.client.get("/api/model-options")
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
            created = client.post("/api/tasks", json={}).json()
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
            settled(client, task)
            self.assertEqual(self.calls[-1][1], "old")
