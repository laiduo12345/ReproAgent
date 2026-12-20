import json
import os
import httpx
import subprocess
import sys
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from wait_clarification import settled

from reproagent.api.main import create_app
from reproagent.infrastructure.agent.adapters import AgentBackendError
from reproagent.infrastructure.agent.outbound import OutboundDenied, OutboundPolicy
from reproagent.infrastructure.agent.settings import _vault, runtime_roles
from reproagent.infrastructure.agent.windows_vault import BridgeUnavailable, WindowsVault
from reproagent.infrastructure.storage.database import connect

from test_real_runtime import _CONFIG


_RESEARCH = "/api/settings/models/research"
_EXECUTION = "/api/settings/models/execution"
_HEADER = "X-ReproAgent-Consent"
_SECRET = "private-fixture-123456"


class VaultBridgeTests(TestCase):
    def test_bridge_uses_pipes_and_never_falls_back_to_another_store(self):
        ref = "catalog-" + "0" * 32
        with (patch.dict(os.environ, {"REPROAGENT_WINDOWS_VAULT_PYTHON": sys.executable}),
              patch("reproagent.infrastructure.agent.windows_vault.subprocess.run") as run,
              patch("reproagent.infrastructure.agent.settings.keyring.get_keyring") as native):
            vault = _vault()
            self.assertIsInstance(vault, WindowsVault)
            run.return_value = subprocess.CompletedProcess([], 0, stdout=b"null")
            vault.set_password("ReproAgent", ref, _SECRET)
            args, kwargs = run.call_args
            self.assertNotIn(_SECRET, repr(args))
            self.assertNotIn("env", kwargs)
            self.assertEqual(json.loads(kwargs["input"]), ["set", "ReproAgent", ref, _SECRET])
            self.assertEqual(kwargs["stderr"], subprocess.DEVNULL)
            run.return_value = subprocess.CompletedProcess([], 0, stdout=json.dumps(_SECRET).encode())
            self.assertEqual(vault.get_password("ReproAgent", ref), _SECRET)
            run.side_effect = subprocess.TimeoutExpired(_SECRET, 10)
            with self.assertRaises(BridgeUnavailable) as caught:
                vault.get_password("ReproAgent", ref)
            self.assertNotIn(_SECRET, str(caught.exception))
            native.assert_not_called()


class ModelSettingsTests(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "tasks.db"
        # Preserve the system location used by Windows SSL initialization.
        environment = {key: value for key, value in os.environ.items() if not key.startswith("REPROAGENT_")}
        self.enterContext(patch.dict(os.environ, {**environment, **_CONFIG}, clear=True))
        self.vault = {}
        service = self.enterContext(patch("reproagent.infrastructure.agent.settings._vault")).return_value
        service.get_password.side_effect = lambda _, ref: self.vault.get(ref)
        service.set_password.side_effect = lambda _, ref, key: self.vault.update({ref: key})
        service.delete_password.side_effect = lambda _, ref: self.vault.pop(ref)
        self.client = self.enterContext(TestClient(create_app(self.path, clarify=None), client=("127.0.0.1", 50000)))
        self.calls = []
        self.body = dict(provider="openai-compatible", endpoint=self.receiver(), model="draft",
                         expected_revision=1, credential="replace", api_key=_SECRET)

    def receiver(self):
        calls = self.calls

        class Receiver(BaseHTTPRequestHandler):
            def do_POST(self):
                data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                calls.append((self.server.server_port, self.headers.get("Authorization"), data))
                self.send_response({"missing": 404, "bad": 401, "error": 500}.get(data["model"], 200))
                self.end_headers()
                content = '{"questions":["Which version?"]}' if data["model"] == "recovered" else _SECRET
                message = {"tool_calls": [{"id": "clarify", "type": "function", "function": {
                    "name": "submit_clarification", "arguments": content,
                }}]} if data.get("tools") else {"content": content}
                self.wfile.write(json.dumps({"choices": [{"message": message}],
                                             "error": {"code": "model_not_found", "message": _SECRET}}).encode())

            def log_message(self, *_):
                pass

        server = ThreadingHTTPServer(("127.0.0.1", 0), Receiver)
        thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_port}"

    def probe(self, draft, role=_RESEARCH):
        response = self.client.post(role + "/test", json=draft)
        self.assertNotIn(_SECRET, response.text)
        self.assertEqual(response.status_code, 200)
        return response.json()["result"]

    def test_role_version_rotation_and_clear_across_restart(self):
        untouched = self.client.get(_EXECUTION).json()
        response = self.client.put(_RESEARCH, json=self.body)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["masked_key"], "••••••••")
        self.assertNotIn(_SECRET, response.text)
        self.assertEqual(self.client.put(_RESEARCH, json=self.body).status_code, 409)
        self.assertEqual(self.client.get(_EXECUTION).json(), untouched)
        self.assertEqual(self.calls, [])
        keep = {**self.body, "expected_revision": 2, "credential": "keep"}
        del keep["api_key"]
        with TestClient(create_app(self.path, clarify=None), client=("127.0.0.1", 50000)) as restarted:
            self.assertEqual(restarted.get(_RESEARCH).json(), response.json())
            self.assertEqual(restarted.put(_RESEARCH, json={**keep, "model": "updated"}).status_code, 200)
        self.assertEqual(runtime_roles(self.path)[0].resolved().api_key, _SECRET)
        self.assertEqual(self.probe({**keep, "expected_revision": 3}), "connected")
        self.assertEqual(self.calls[0][1], "Bearer " + _SECRET)
        self.client.put(_RESEARCH, json={**self.body, "expected_revision": 3, "api_key": "rotated"})
        self.assertEqual(list(self.vault.values()), ["rotated"])
        self.client.put(_RESEARCH, json={**keep, "expected_revision": 4, "credential": "clear"})
        self.assertEqual(self.vault, {})
        self.assertIsNone(self.client.get(_RESEARCH).json()["masked_key"])
        for path in self.path.parent.rglob("*"):
            if path.is_file():
                self.assertNotIn(_SECRET.encode(), path.read_bytes())

    def test_validation_errors_do_not_echo_invalid_input_or_fallback_to_plaintext(self):
        for change in (dict(credential="keep"), dict(api_key=None), dict(endpoint="https://a:b@invalid"),
                       dict(endpoint="https://invalid/?api_key=" + _SECRET), dict(endpoint="ftp://example.org"),
                       dict(endpoint="http://user:password@example.org/"), dict(endpoint="http://example.org/#x"),
                       dict(expected_revision=True), dict(provider="codex"), {_SECRET: True}):
            response = self.client.put(_RESEARCH, json={**self.body, **change})
            self.assertEqual(response.status_code, 422)
            self.assertNotIn(_SECRET, response.text)
        with patch("reproagent.infrastructure.agent.settings._vault", side_effect=Exception(_SECRET)):
            failed = self.client.put(_RESEARCH, json=self.body)
            self.assertEqual(failed.status_code, 503)
            self.assertNotIn(_SECRET, failed.text)
        self.assertEqual(self.client.get(_RESEARCH).json()["revision"], 1)

    def test_direct_probe_sends_only_one_ping_without_saving_the_draft(self):
        second = self.receiver()
        self.assertEqual(self.probe(self.body), "connected")
        self.assertEqual(self.calls, [(int(self.body["endpoint"].split(":")[-1]), "Bearer " + _SECRET,
                                       {"messages": [{"role": "user", "content": "ping"}], "model": "draft"})])
        for model, result in (("bad", "auth_failed"), ("missing", "model_not_found"), ("error", "provider_error")):
            self.assertEqual(self.probe({**self.body, "endpoint": second, "model": model}, _EXECUTION), result)
        self.assertNotEqual(self.calls[0][0], self.calls[-1][0])
        self.assertEqual(self.vault, {})
        self.assertEqual(self.client.get(_RESEARCH).json()["revision"], 1)
        with patch("httpx.AsyncHTTPTransport.handle_async_request", side_effect=httpx.ConnectError("refused")):
            self.assertEqual(self.probe(self.body), "unreachable")

    def test_task_notice_distinguishes_models_and_private_paths_without_disclosing_them(self):
        task = self.client.post("/api/tasks", json={}).json()
        path = f"/api/tasks/{task['id']}/consent"
        grant = self.client.get(path).json()
        for term in ("Research", "Execution", "工件摘录", "检查输出", "检索", "验收条件"):
            self.assertIn(term, grant["notice"])
        previous = grant
        for revision, (route, model) in enumerate((("a", "one"), ("b", "one"), ("b", "two")), 1):
            draft = {**self.body, "endpoint": self.body["endpoint"] + "/private-" + route + "/v1",
                     "model": model, "expected_revision": revision}
            self.assertEqual(self.client.put(_EXECUTION, json=draft).status_code, 200)
            new_id = self.client.post("/api/tasks", json={}).json()["id"]
            current = self.client.get(f"/api/tasks/{new_id}/consent").json()
            self.assertIn("模型 " + model, current["notice"])
            self.assertNotEqual(current["notice"], previous["notice"])
            self.assertNotEqual(current["scope"], previous["scope"])
            self.assertNotIn("private-", current["notice"])
            self.assertEqual(self.probe({**draft, "expected_revision": revision + 1}, _EXECUTION), "connected")
            self.assertNotIn(_SECRET, current["notice"])
            stale = self.client.post("/api/tasks", json={}, headers={_HEADER: previous["scope"]})
            self.assertEqual(stale.status_code, 403)
            self.assertEqual(self.client.get(path).json(), {**grant, "state": "mismatch"})
            previous = current
        self.assertEqual(len(self.client.get("/api/tasks").json()), 4)
        self.assertEqual([call[2]["model"] for call in self.calls], ["one", "one", "two"])

    def test_credential_rotation_blocks_stale_clients(self):
        self.assertEqual(self.client.put(_RESEARCH, json=self.body).status_code, 200)
        original = OutboundPolicy.configured(self.path)
        task = self.client.post("/api/tasks", json={}).json()
        rotated = {**self.body, "expected_revision": 2, "api_key": "rotated"}
        self.assertEqual(self.client.put(_RESEARCH, json=rotated).status_code, 200)
        self.assertEqual(OutboundPolicy.configured(self.path).scope, original.scope)
        with self.assertRaises(OutboundDenied):
            original.reserve(task["id"])
        self.assertEqual(self.client.get(f"/api/tasks/{task['id']}/consent").json()["used"], 0)
        self.assertEqual(self.calls, [])

    def test_retired_role_requires_a_new_api_selection_even_with_environment_defaults(self):
        with closing(connect(self.path)) as db:
            data = dict(provider="codex", endpoint="", model="", reference=None, revision=4)
            db.execute("INSERT INTO settings VALUES ('model:research',?,0)", (json.dumps(data),))
            db.commit()
        role = self.client.get(_RESEARCH).json()
        self.assertEqual((role["provider"], role["endpoint"], role["model"], role["revision"]),
                         ("openai-compatible", "", "", 4))
        self.assertFalse(self.client.get("/api/model-options").json()["valid"]["research"])
        self.assertEqual(self.client.post("/api/tasks", json={}).status_code, 409)
        self.assertEqual(self.client.post(_RESEARCH + "/test", json={**self.body, "provider": "codex",
                                                                    "expected_revision": 4}).status_code, 422)
        updated = self.client.put(_RESEARCH, json={**self.body, "expected_revision": 4})
        self.assertEqual(updated.status_code, 200)
        self.assertTrue(self.client.get("/api/model-options").json()["valid"]["research"])
        self.assertFalse(self.calls)

    def test_offline_mode_does_not_send_probes(self):
        with TestClient(create_app(self.path), client=("127.0.0.1", 50000)) as stub:
            self.assertEqual(stub.post(_RESEARCH + "/test", json=self.body).status_code, 403)
        self.assertEqual(self.calls, [])

    def test_api_failure_preserves_input_and_metering_then_new_task_uses_current_model(self):
        draft = {**self.body, "model": "failing"}
        with patch("reproagent.infrastructure.agent.openai_compatible.OpenAICompatibleModel.complete",
                   side_effect=AgentBackendError(_SECRET, total_tokens=7)):
            self.assertEqual(self.client.put(_RESEARCH, json=draft).status_code, 200)
            body = {"prompt": "synthetic input"}
            task = self.client.post("/api/tasks", json=body).json()
            path = "/api/tasks/" + task["id"]
            settled(self.client, path)
            grant = self.client.get(path + "/consent").json()
            self.assertEqual(grant["used"], 1)
            self.assertEqual(self.client.get(path + "/budget").json()["used"]["tokens"], 7)

        saved = {**self.body, "model": "recovered", "expected_revision": 2}
        self.assertEqual(self.client.put(_RESEARCH, json=saved).status_code, 200)
        self.assertEqual(self.client.post("/api/tasks", json=body, headers={_HEADER: grant["scope"]}).status_code, 403)
        self.assertEqual(self.client.post(path + "/messages", json={"text": "retry"}).status_code, 403)
        self.assertEqual(self.calls, [])
        new = self.client.post("/api/tasks", json=body).json()
        settled(self.client, "/api/tasks/" + new["id"])
        self.assertNotEqual(new["id"], task["id"])
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.client.get(path + "/consent").json(), {**grant, "state": "mismatch"})
        self.assertEqual(self.client.get(path + "/messages").json()[0]["text"], body["prompt"])
        for route in ("/events", "/messages", "/budget"):
            response = self.client.get(path + route)
            self.assertEqual(response.status_code, 200)
            self.assertNotIn(_SECRET, response.text)

    def test_changed_scope_blocks_old_task_and_inflight_clients(self):
        policy = OutboundPolicy.configured(self.path)
        task = self.client.post("/api/tasks", json={}).json()
        path = "/api/tasks/" + task["id"]
        self.client.put(_RESEARCH, json=self.body)
        self.assertEqual(self.client.post(_RESEARCH + "/test", json=self.body).status_code, 409)
        for endpoint in (self.receiver(), self.body["endpoint"] + "/different"):
            draft = {**self.body, "expected_revision": 2, "credential": "keep", "endpoint": endpoint}
            del draft["api_key"]
            self.assertEqual(self.client.put(_RESEARCH, json=draft).status_code, 422)
            self.assertEqual(self.client.post(_RESEARCH + "/test", json=draft).status_code, 422)
        self.assertEqual(self.client.get(path + "/consent").json()["state"], "mismatch")
        self.assertEqual(self.client.post(path + "/messages", json={"content": "private"}).status_code, 403)
        with self.assertRaises(OutboundDenied):
            policy.reserve(task["id"])
        self.assertEqual(self.calls, [])
