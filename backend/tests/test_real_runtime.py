import asyncio
import io
import json
import os
import unittest
from threading import Event
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from time import sleep
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from urllib.parse import parse_qs, urlsplit
from urllib.request import Request
from zipfile import ZipFile

import httpx
from fastapi.testclient import TestClient

from reproagent.api.main import create_app
from reproagent.application.agents.research import ResearchAgent
from reproagent.domain.enums import FactLevel
from reproagent.domain.models import GoalFact, canonical_json_sha256
from reproagent.domain.ports import ExecutionBlocker, RunContext
from reproagent.infrastructure.agent.adapters import AgentBackendError, AgentTurn, TransientModelError
from reproagent.infrastructure.agent.outbound import OutboundDenied, OutboundPolicy, TaskModel, TaskSearch
from reproagent.infrastructure.agent.runtime import RuntimeConfigurationError, model_backend, model_configuration
from reproagent.infrastructure.search.public import CommunityResearch
from reproagent.infrastructure.sandbox.planning import Image, Inventory
from reproagent.infrastructure.storage import EventRepository
from reproagent.infrastructure.storage.jobs import JobRepository
from reproagent.infrastructure.storage.quota import HostResources
from reproagent.worker.runtime import real_worker
from reproagent.worker.stubs import FakeSandbox

from test_domain_contracts import ARTIFACT, make_goal, make_package
from test_verification import assertion_report, result
from wait_clarification import settled


def tool_message(*calls):
    return {"content": None, "tool_calls": [
        {"type": "function", "id": str(index), "function": {"name": name, "arguments": json.dumps(arguments)}}
        for index, (name, arguments) in enumerate(calls)
    ]}


def model_transport(handler):
    def respond(request):
        body = handler(Request(str(request.url), request.content, dict(request.headers)), timeout=60)
        return httpx.Response(200, content=body.read())
    return patch("httpx.AsyncHTTPTransport.handle_async_request",
                 side_effect=httpx.MockTransport(respond).handle_async_request)


_PATCH = """diff --git a/reproduce.py b/reproduce.py
--- a/reproduce.py
+++ b/reproduce.py
@@ -1 +1 @@
-print('before')
+print('after')
"""
_SAMPLE = b"id\n72849\n\n"


class FixtureSandbox(FakeSandbox):
    """Use real workflow components with scripted responses at the Docker boundary."""

    def __init__(self, *, owner, **_):
        super().__init__()
        self.owner = owner
        self.frozen_wheelhouse = None
        self.mounted = {}
        self.expected = b"approved failure"
        self.closed = False
        self.syntax_failures = 0

    def image_digest(self, sandbox_id):
        return "b" * 64

    def environment_lock(self, digest):
        if digest != "b" * 64:
            raise AssertionError("Unexpected image digest")
        return {"interpreter": "/usr/bin/python3.12", "version": "3.12.10", "wheels": {}}

    def environment_planner(self):
        planner = AsyncMock()
        planner.inventory.return_value = Inventory((Image("python:3.12-slim", "3.12.10"),), ())
        return planner

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        self.closed = True
        if self._workspaces:
            raise AssertionError("A sandbox was not destroyed.")

    async def mount_readonly(self, sandbox_id, path, artifact):
        self.mounted.setdefault(sandbox_id, {})[path] = artifact.sha256

    async def apply_patch(self, sandbox_id, patch):
        before = self._workspace(sandbox_id)["reproduce.py"].decode().strip()
        after = f"bad_{self.syntax_failures}(" if self.syntax_failures else "print('after')"
        expected = _PATCH.replace("print('before')", before).replace("print('after')", after)
        if patch != expected.encode():
            raise AssertionError("Unexpected fixture patch")
        await self.write_file(sandbox_id, "reproduce.py", (after + "\n").encode())

    async def export_diff(self, sandbox_id):
        return _PATCH.encode()

    async def exec_cmd(self, sandbox_id, argv, *, timeout_ms, cwd=".", repair=False, on_output=None):
        if argv[:4] == ("python", "-I", "-B", "-c") and argv[-2] == "/oracle":
            return result(json.dumps(self.mounted[sandbox_id]).encode())
        files = self._workspace(sandbox_id)
        if files["sample.csv"] != _SAMPLE:
            raise AssertionError("The run used different bytes from the approved attachment.")
        if argv == ("python", "-I", "-B", "-m", "ast", "./reproduce.py"):
            if self.syntax_failures:
                failure = f"syntax error {self.syntax_failures}: ".encode() + b"x" * 5000
                self.syntax_failures -= 1
                return result(code=1, stderr=failure)
            return result(b"Module")
        if argv[-1] == "baseline":
            raise AssertionError("A research script cannot decide whether a new baseline reproduced.")
        if argv[-1] == "fix":
            return assertion_report(("fixed", files["reproduce.py"] == b"print('after')\n"))
        if argv != ("python", "reproduce.py"):
            raise AssertionError("Unexpected reproduction command")
        if files["reproduce.py"] == b"print('after')\n":
            return result(b"after")
        return result(code=1, stderr=self.expected)


_CONFIG = {
    "REPROAGENT_API_MODE": "real", "REPROAGENT_WHEELHOUSE": "",
    "REPROAGENT_REQUEST_LIMIT": "20", "REPROAGENT_MODEL_BACKEND": "openai-compatible",
    "REPROAGENT_MODEL_BASE_URL": "https://model.example.org/v1", "REPROAGENT_MODEL": "offline-fixture",
}


class RealRuntimeTests(unittest.TestCase):
    def resolve_live(self, client, base, action):
        for _ in range(150):
            for item in client.get(base + "/approvals").json():
                if item.get("offer") and item["status"] == "pending":
                    self.assertEqual(item["allowed_actions"], ["extend", "deny"])
                    self.assertEqual(item["offer"]["dimension"], "requests")
                    url = base + "/approvals/" + item["request_id"] + "/decision"
                    body = dict(action=action, expected_revision=item["revision"], command_id="one-click")
                    response = client.post(url, json=body)
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual(client.post(url, json=body).json(), response.json())
                    return
            sleep(0.02)
        self.fail("Missing live clarification approval")

    def test_consent_is_task_scoped_read_only_and_survives_policy_changes(self):
        database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        model = AsyncMock()
        model.run.side_effect = AgentBackendError("private provider response")
        env = {**_CONFIG, "REPROAGENT_REQUEST_LIMIT": "1", "REPROAGENT_MODEL_API_KEY": "private-key"}
        self.enterContext(patch.dict(os.environ, env, clear=True))
        self.enterContext(patch("reproagent.api.main.model_backend", return_value=model))
        with TestClient(create_app(database, clarify=None)) as client:
            policy = OutboundPolicy.lookup(database)
            first, second = [
                "/api/tasks/" + client.post("/api/tasks", json={}).json()["id"]
                for _ in range(2)
            ]
            grant = client.get(first + "/consent").json()
            self.assertRegex(grant["at"], r"^\d{4}-\d\d-\d\dT.*Z$")
            self.assertEqual(grant, {
                "state": "active", "scope": policy.scope, "notice": policy.notice,
                "used": 0, "limit": 1, "at": grant["at"],
            })
            self.assertNotIn("private-key", str(grant))
            model.run.assert_not_awaited()
            self.assertEqual(client.post(first + "/messages", json={"text": "private"}).status_code, 201)
            settled(client, first)
            self.assertEqual(client.get(first + "/messages").json()[-1]["generation_status"], "failed")
            self.assertEqual(client.post(first + "/messages", json={"text": "retry"}).status_code, 201)
            self.resolve_live(client, first, "deny")
            settled(client, first)
            self.assertEqual(client.get(first + "/messages").json()[-1]["generation_status"], "failed")
            self.assertEqual(client.get(second + "/consent").json()["used"], 0)
            self.assertEqual(client.delete(second).status_code, 204)
            self.assertEqual(client.get(second + "/consent").status_code, 404)
        with TestClient(create_app(database, clarify=None)) as client:
            self.assertEqual(client.get(first + "/consent").json(), {**grant, "state": "exhausted", "used": 1})
        changed = {**grant, "state": "mismatch", "used": 1}
        with patch.dict(os.environ, {"REPROAGENT_MODEL": "other"}), TestClient(create_app(database, clarify=None)) as client:
            self.assertEqual(client.get(first + "/consent").json(), changed)
            self.assertEqual(client.post(first + "/messages", json={"text": "different"}).status_code, 403)
        with TestClient(create_app(database)) as client:
            self.assertEqual(client.get(first + "/consent").json(), changed)
            offline = client.post("/api/tasks", json={}).json()["id"]
            self.assertEqual(client.get(f"/api/tasks/{offline}/consent").json(), {"state": "offline"})
        model.run.assert_awaited_once()

    def test_api_is_the_only_backend_and_does_not_require_an_explicit_selector(self):
        env = {key: value for key, value in _CONFIG.items() if key != "REPROAGENT_MODEL_BACKEND"}
        with patch.dict(os.environ, env, clear=True):
            for role in ("research", "execution"):
                self.assertEqual(model_configuration(role).kind, "openai-compatible")
            os.environ["REPROAGENT_EXECUTION_MODEL_BACKEND"] = "codex"
            with self.assertRaises(RuntimeConfigurationError):
                model_backend("execution")

    def test_empty_real_host_can_configure_models_without_creating_stub_tasks(self):
        database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        with (patch.dict(os.environ, {**_CONFIG, "REPROAGENT_MODEL_BACKEND": ""}, clear=True),
              TestClient(create_app(database, clarify=None), client=("127.0.0.1", 50000)) as client):
            self.assertEqual(client.get("/api/settings/model-catalog").json()["catalog"]["providers"], [])
            self.assertEqual(client.post("/api/tasks", json={}).status_code, 409)
            self.assertEqual(client.get("/api/tasks").json(), [])

    def test_import_clarification_search_and_blocker_at_the_http_boundary(self):
        database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        self.enterContext(patch.dict(os.environ, {
            **_CONFIG, "REPROAGENT_REQUEST_LIMIT": "8", "REPROAGENT_MODEL_API_KEY": "fixture-key",
        }, clear=True))
        public, prompts = [], []

        def receive_public(request):
            self.assertEqual(request.method, "GET")
            self.assertNotIn("Authorization", request.headers)
            url = urlsplit(str(request.url.copy_with(host=request.headers["Host"])))
            public.append((url.netloc, url.path, parse_qs(url.query)))
            if url.path.startswith("/repos/"):
                payload = {"title": "fixture", "body": "discussion-excerpt"}
            else:
                payload = {"items": [{"title": "source", "html_url": "https://github.com/example/test/issues/1"}]}
            return httpx.Response(200, stream=httpx.ByteStream(json.dumps(payload).encode()))

        def receive_model(request, *, timeout):
            self.assertEqual(request.full_url, _CONFIG["REPROAGENT_MODEL_BASE_URL"] + "/chat/completions")
            self.assertEqual(request.get_header("Authorization"), "Bearer fixture-key")
            data = json.loads(request.data)
            self.assertEqual(data["model"], _CONFIG["REPROAGENT_MODEL"])
            prompt = data["messages"][0]["content"]
            self.assertNotIn("fixture-key", prompt)
            prompts.append(json.loads(data["messages"][1]["content"]))
            name, arguments = [
                ("submit_clarification", {"questions": ["Which version?"]}),
                ("assess_failure", {"action": "research", "reason": "Check dependencies."}),
                ("search_public", {"query": "dependency resolution"}),
                ("submit_plan", {"questions": ["Which version?"]}),
            ][len(prompts) - 1]
            return io.BytesIO(json.dumps({"choices": [{"message": tool_message((name, arguments))}]}).encode())

        # Preserve URL parsing, provider fan-out and request serialization.
        self.enterContext(patch("reproagent.infrastructure.search.public._resolve", return_value="8.8.8.8"))
        self.enterContext(patch("reproagent.infrastructure.agent.openai_compatible.build_opener",
                                return_value=SimpleNamespace(open=receive_model)))
        def respond(request):
            if request.method == "GET":
                return receive_public(request)
            body = receive_model(Request(str(request.url), request.content, dict(request.headers)), timeout=60)
            return httpx.Response(200, content=body.read())
        self.enterContext(patch("httpx.AsyncHTTPTransport.handle_async_request",
                                side_effect=httpx.MockTransport(respond).handle_async_request))
        client = self.enterContext(TestClient(create_app(database, clarify=None)))
        self.assertEqual((public, prompts), ([], []))
        task = client.post("/api/tasks", json={}).json()["id"]
        path = "/api/tasks/" + task
        notice = client.get(path + "/consent").json()["notice"]
        for value in ("GitHub", "Stack Exchange", "公开 HTTPS", "工件摘录", "model.example.org"):
            self.assertIn(value, notice)
        link = {"url": "https://github.com/example/test/issues/1?private=omit"}
        with patch.dict(os.environ, {"REPROAGENT_MODEL": "unapproved"}):
            self.assertEqual(client.post(path + "/imports", json=link).status_code, 403)
        self.assertEqual((public, prompts), ([], []))
        self.assertEqual(client.post(path + "/imports", json=link).status_code, 201)
        settled(client, path)
        self.assertEqual(public, [("api.github.com", "/repos/example/test/issues/1", {})])
        self.assertIn("discussion-excerpt", prompts[0]["conversation"][0]["text"])

        policy = OutboundPolicy.configured(database)
        search = TaskSearch(CommunityResearch(), policy, task)
        asyncio.run(search.fetch("https://docs.python.org/3/library/csv.html"))
        self.assertEqual(public[1], ("docs.python.org", "/3/library/csv.html", {}))
        store = AsyncMock()
        store.read_slice.return_value = b"private-log"
        agent = ResearchAgent(TaskModel(model_backend("research"), policy, task), search, store)
        goal = make_goal(task_id=task)
        ctx = RunContext(task_id=task, run_id="run", emit_event=AsyncMock(), confirmed_goal=goal)
        blocker = ExecutionBlocker(attempt_id="attempt", description="private-blocker", artifacts=(ARTIFACT,))
        asyncio.run(agent.research_blocker(ctx, make_package(task_id=task, goal_version=goal.reference()), blocker))
        self.assertCountEqual([item[:2] for item in public[2:]], [
            ("api.github.com", "/search/issues"), ("api.stackexchange.com", "/2.3/search/advanced"),
        ])
        for _, _, params in public[2:]:
            self.assertIn("dependency resolution", params["q"][0])
        self.assertNotIn("private", str(public))
        self.assertNotIn("discussion-excerpt", str(public))
        self.assertNotIn("private-log", str(prompts[1]))
        self.assertNotIn("private-log", str(prompts[2]["diagnosis"]))
        self.assertNotIn("private-blocker", str(prompts))
        self.assertEqual(client.get(path + "/consent").json()["state"], "exhausted")
        self.assertEqual(client.post(path + "/imports", json=link).status_code, 403)
        with self.assertRaises(OutboundDenied):
            asyncio.run(search.search("blocked", limit=1))
        with self.assertRaises(OutboundDenied):
            asyncio.run(search.fetch("https://docs.python.org/3/"))
        self.assertEqual((len(public), len(prompts)), (4, 4))

    def test_shared_and_independent_roles_bind_consent_to_both_destinations(self):
        database = Path("unused.sqlite3")
        shared = {**_CONFIG, "REPROAGENT_MODEL_API_KEY": "shared-fixture-key"}
        with patch.dict(os.environ, shared, clear=True):
            original = OutboundPolicy.configured(database)
            shared_scope = model_configuration().public_scope
            self.assertNotIn("是否允许", original.notice)
            previous_notice = original.notice + "是否允许本任务按以上范围发送数据？"
            self.assertEqual(original.scope, canonical_json_sha256([previous_notice, shared_scope, shared_scope]))
            with patch.dict(os.environ, {"REPROAGENT_RESEARCH_MODEL": shared_scope[2]}):
                self.assertEqual(OutboundPolicy.configured(database).scope, original.scope)
            with patch.dict(os.environ, {"REPROAGENT_EXECUTION_MODEL_API_KEY": "rotated-fixture-key"}):
                self.assertEqual(OutboundPolicy.configured(database).scope, original.scope)
            with patch.dict(os.environ, {"REPROAGENT_EXECUTION_MODEL_BASE_URL": "https://repair.example.org/v1/"}):
                self.assertIsNone(model_configuration("execution").api_key)
                self.assertEqual(model_configuration("research").api_key, "shared-fixture-key")
                self.assertNotIn("shared-fixture-key", repr(model_configuration("research")))
                changed = OutboundPolicy.configured(database)
                self.assertNotEqual(changed.scope, original.scope)
                self.assertIn("model.example.org", changed.notice)
                self.assertIn("repair.example.org", changed.notice)

    def test_existing_public_page_grant_cannot_gain_new_providers_or_generic_imports(self):
        from reproagent.infrastructure.agent.outbound import _PREVIOUS_NOTICE

        database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        self.enterContext(patch.dict(os.environ, _CONFIG, clear=True))
        with patch("reproagent.infrastructure.agent.outbound._PUBLIC_NOTICE", _PREVIOUS_NOTICE), \
                TestClient(create_app(database, clarify=None)) as client:
            task_id = client.post("/api/tasks", json={}).json()["id"]
        policy = OutboundPolicy.lookup(database, task_id)
        self.assertIn(_PREVIOUS_NOTICE, policy.notice)
        denied = TaskSearch(AsyncMock(), policy, task_id)
        with self.assertRaises(OutboundDenied):
            asyncio.run(denied.search("numpy", limit=1, sources=("pypi",)))
        with self.assertRaises(OutboundDenied):
            policy.reserve(task_id, import_url="https://example.org/")
        denied.source.search.assert_not_awaited()
        policy.reserve(task_id, import_url="https://github.com/example/example/issues/1")
        policy.reserve(task_id, public_page=True)

    def test_legacy_document_notice_keeps_scope_and_counts_without_extending_page_access(self):
        database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        self.enterContext(patch.dict(os.environ, _CONFIG, clear=True))
        previous = (
            "公开资料 · 导入链接时向 GitHub 或 Stack Exchange 提交资源标识。检索时向两者发送目标检索词，"
            "并可能读取 Python、pandas、NumPy 和 OpenCV 官方文档。"
        )
        with patch("reproagent.infrastructure.agent.outbound._PUBLIC_NOTICE", previous), \
                TestClient(create_app(database, clarify=None)) as client:
            task_id = client.post("/api/tasks", json={}).json()["id"]
            endpoint = f"/api/tasks/{task_id}/consent"
            original = client.get(endpoint).json()
            self.assertIn(previous, original["notice"])
        with TestClient(create_app(database, clarify=None)) as client:
            self.assertEqual(client.get(endpoint).json(), original)
            policy = OutboundPolicy.lookup(database, task_id)
            self.assertNotEqual(policy.scope, OutboundPolicy.lookup(database).scope)
            source = AsyncMock()
            search = TaskSearch(source, policy, task_id)
            asyncio.run(search.search("runtime compatibility", limit=1))
            with self.assertRaises(OutboundDenied):
                asyncio.run(search.fetch("https://other.example.org/"))
            source.fetch.assert_not_awaited()
            self.assertEqual(client.get(endpoint).json(), {**original, "used": 2})
            for changes in ({"REPROAGENT_REQUEST_LIMIT": "40"}, {"REPROAGENT_MODEL": "other"}):
                with patch.dict(os.environ, changes):
                    self.assertEqual(client.get(endpoint).json()["state"], "mismatch")

    def test_notice_upgrade_preserves_history_but_cannot_expand_an_existing_grant(self):
        database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        self.enterContext(patch.dict(os.environ, _CONFIG, clear=True))
        current = OutboundPolicy.configured(database)
        previous = OutboundPolicy(database, "previous-scope", "仅同意发送对话", current.limit)
        with (patch.object(OutboundPolicy, "configured", return_value=previous),
              patch("reproagent.api.main.model_backend") as model,
              TestClient(create_app(database, clarify=None)) as client):
            model.return_value.run = AsyncMock(side_effect=AgentBackendError("unavailable"))
            task = client.post("/api/tasks", json={"prompt": "原始输入"}).json()
            settled(client, "/api/tasks/" + task["id"])
            path = "/api/tasks/" + task["id"]
            saved = client.get(path + "/consent").json()
            self.assertEqual(saved["used"], 1)
        with TestClient(create_app(database, clarify=None)) as client:
            self.assertEqual(client.get(path + "/consent").json(), {**saved, "state": "mismatch"})
            self.assertEqual(client.post(path + "/messages", json={"text": "later"}).status_code, 403)
            self.assertEqual(client.get(path + "/messages").json()[0]["text"], "原始输入")
            self.assertNotEqual(current.scope, saved["scope"])
            with self.assertRaises(OutboundDenied):
                current.reserve(task["id"])

    def test_network_retries_count_once_and_meter_each_call(self):
        database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        model = AsyncMock()
        model.run.side_effect = TransientModelError("connection reset")
        env = {**_CONFIG, "REPROAGENT_REQUEST_LIMIT": "2"}
        with (patch.dict(os.environ, env), patch("reproagent.api.main.model_backend", return_value=model),
              patch("reproagent.infrastructure.agent.retry.sleep", new_callable=AsyncMock),
              TestClient(create_app(database, clarify=None)) as client):
            created = client.post("/api/tasks", json={"prompt": "hello"}).json()
            path = "/api/tasks/" + created["id"]
            settled(client, path)
            self.assertEqual(model.run.await_count, 6)
            self.assertEqual(client.get(path + "/consent").json()["used"], 1)
            self.assertEqual(len(client.get(path + "/budget").json()["charges"]), 6)
            rows = client.get(path + "/messages").json()
            self.assertEqual([m["role"] for m in rows], ["user", "assistant"])
            self.assertEqual(rows[-1]["generation_status"], "failed")
            self.assertTrue(rows[-1]["text"])
            self.assertNotIn("connection reset", rows[-1]["text"])

    def test_stop_cancels_real_backoff_before_another_billable_request(self):
        database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        entered, cancelled = Event(), Event()

        async def backoff(delay):
            self.assertLessEqual(delay, 1)
            entered.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        model = AsyncMock()
        model.run.side_effect = TransientModelError("connection reset")
        with (patch.dict(os.environ, _CONFIG), patch("reproagent.api.main.model_backend", return_value=model),
              patch("reproagent.infrastructure.agent.retry.sleep", backoff),
              TestClient(create_app(database, clarify=None)) as client):
            task = client.post("/api/tasks", json={"prompt": "test"}).json()
            self.assertTrue(entered.wait(5))
            path = "/api/tasks/" + task["id"]
            turn = task["clarification_id"]
            self.assertEqual(client.post(f"{path}/clarifications/{turn}/stop").json()["status"], "stopped")
            self.assertTrue(cancelled.wait(2))
            self.assertEqual(model.run.await_count, 1)
            self.assertEqual(len(client.get(path + "/messages").json()), 1)

    def test_direct_task_rejects_stale_scope_and_failed_clarification_keeps_the_task_id(self):
        database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        model = AsyncMock()
        model.run.side_effect = AgentBackendError("private provider response")
        with (patch.dict(os.environ, _CONFIG), patch("reproagent.api.main.model_backend", return_value=model),
              TestClient(create_app(database, clarify=None)) as client):
            body = {"prompt": "first message"}
            self.assertEqual(client.post("/api/tasks", json=body,
                             headers={"X-ReproAgent-Consent": "stale"}).status_code, 403)
            self.assertEqual(client.get("/api/tasks").json(), [])
            model.run.assert_not_awaited()
            created = client.post("/api/tasks", json=body)
            self.assertEqual(created.status_code, 201)
            path = "/api/tasks/" + created.json()["id"]
            settled(client, path)
            messages = client.get(path + "/messages").json()
            self.assertEqual(messages[0]["text"], body["prompt"])
            self.assertIn("已保存", messages[1]["text"])
            self.assertNotIn("private provider response", str(messages))
            model.run.side_effect = None
            model.run.return_value = AgentTurn('{"questions":["Which version?"]}')
            self.assertEqual(client.post(path + "/messages", json={"text": "continue"}).status_code, 201)
            settled(client, path)
            self.assertEqual(len(client.get("/api/tasks").json()), 1)
            model.run.assert_awaited()

    def test_confirmation_with_new_conditions_updates_draft_in_a_single_turn(self):
        database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        model = AsyncMock()

        async def respond(prompt):
            data = json.loads(prompt.split("Input data:\n", 1)[1])
            message_id = data["conversation"][-1]["id"]
            return AgentTurn(json.dumps({"confirms_goal": True, "facts": [{
                "field_path": "constraints",
                "fact": {"value": "Keep Python 3.12", "level": "confirmed", "source_refs": [message_id]},
            }]}))

        model.run.side_effect = respond
        with (patch.dict(os.environ, {**_CONFIG, "REPROAGENT_REQUEST_LIMIT": "1"}),
              patch("reproagent.api.main.model_backend", return_value=model),
              TestClient(create_app(database, clarify=None)) as client):
            task = client.post("/api/tasks", json={}).json()
            path = "/api/tasks/" + task["id"]
            goal = client.patch(path + "/goal", json={
                "expected_revision": task["revision"], "goal": "Reproduce", "observed_behavior": "fails",
                "expected_behavior": "passes",
            }).json()
            review = {
                "reviewed": {**{key: goal[key] for key in ("version", "content_hash")}, "object_id": goal["goal_id"]},
                "expected_revision": client.get(path).json()["revision"],
            }
            response = client.post(path + "/messages", json={
                "text": "确认目标，但必须保留 Python 3.12", "reviewed_goal": review,
            })
            self.assertEqual(response.status_code, 201, response.text)
            settled(client, path)
            updated = client.get(path + "/goal").json()
            self.assertGreater(updated["version"], goal["version"])
            self.assertEqual(updated["constraints"][0]["value"], "Keep Python 3.12")
            self.assertEqual(client.get(path).json()["waiting_reason"], "confirm_goal")
            model.run.assert_awaited_once()

    def test_default_1000_preserves_old_grants_and_extend_never_resends_chat(self):
        db = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        self.enterContext(patch.dict(os.environ, _CONFIG, clear=True))
        with TestClient(create_app(db, clarify=None)) as api:
            key = api.post("/api/tasks", json={}).json()["id"]
            OutboundPolicy.lookup(db, key).reserve(key, 20)
        del os.environ["REPROAGENT_REQUEST_LIMIT"]
        with TestClient(create_app(db, clarify=None)) as api:
            base = "/api/tasks/" + key
            self.assertEqual(api.get(base + "/consent").json()["state"], "exhausted")
            other = api.post("/api/tasks", json={}).json()["id"]
            self.assertEqual(api.get("/api/tasks/" + other + "/consent").json()["limit"], 1000)
            item, = api.get(base + "/approvals").json()
            self.assertFalse(item["request_budget"]["restart"])
            url = base + "/approvals/" + item["request_id"] + "/decision"
            cmd = dict(action="extend", command_id="grant", expected_revision=item["revision"],
                       reason="增加外发额度", request_limit=300)
            with patch.dict(os.environ, {"REPROAGENT_MODEL": "changed"}):
                self.assertEqual(api.post(url, json=cmd).status_code, 403)
            self.assertEqual(api.post(url, json=cmd).status_code, 200)
            grant = api.get(base + "/consent").json()
            self.assertEqual((grant["used"], grant["limit"], grant["state"]), (20, 300, "active"))
            self.assertEqual(api.get(base + "/messages").json(), [])
            self.assertEqual(api.get(base).json()["status"], "CREATED")
            OutboundPolicy.lookup(db, key).reserve(key, 280)
            second, old = api.get(base + "/approvals").json()
            self.assertNotEqual(second["request_id"], old["request_id"])
            self.assertEqual(second["request_budget"]["minimum"], 301)
            self.assertEqual(old["status"], "resolved")

    def test_empty_request_limit_blocks_real_launch_and_stub_cannot_import_public_urls(self):
        database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        with patch.dict(os.environ, {**_CONFIG, "REPROAGENT_REQUEST_LIMIT": ""}):
            with self.assertRaisesRegex(RuntimeConfigurationError, "REPROAGENT_REQUEST_LIMIT"):
                with TestClient(create_app(database, clarify=None)):
                    self.fail("The API started without a request budget.")
            with self.assertRaisesRegex(RuntimeConfigurationError, "REPROAGENT_REQUEST_LIMIT"):
                real_worker(database)
        with (patch.dict(os.environ, {"REPROAGENT_API_MODE": "stub"}),
              patch("reproagent.api.main.PublicDiscussionImporter") as importer,
              TestClient(create_app(database, clarify=None)) as client):
            task = client.post("/api/tasks", json={}).json()
            response = client.post(f"/api/tasks/{task['id']}/imports",
                                   json={"url": "https://github.com/example/project/issues/1"})
            self.assertEqual(response.status_code, 403)
            importer.assert_not_called()

    def test_task_model_measures_backend_duration_after_authorization(self):
        backend = AsyncMock()
        policy = unittest.mock.Mock()
        call = TaskModel(backend, policy, "task-1")
        policy.reserve.side_effect = OutboundDenied("missing grant")
        with patch("reproagent.infrastructure.agent.outbound.perf_counter_ns") as clock:
            with self.assertRaises(OutboundDenied):
                asyncio.run(call.run("test"))
            clock.assert_not_called()
        backend.run.assert_not_awaited()

        policy.reserve.side_effect = None
        backend.run.side_effect = [AgentTurn("result", total_tokens=23), AgentBackendError("failure", total_tokens=7)]
        with patch("reproagent.infrastructure.agent.outbound.perf_counter_ns",
                   side_effect=[1_000, 4_001_000, 5_000_000, 12_000_000]):
            turn = asyncio.run(call.run("test"))
            self.assertEqual((turn.total_tokens, turn.elapsed_ms), (23, 4))
            with self.assertRaises(AgentBackendError) as failed:
                asyncio.run(call.run("test"))
            self.assertEqual((failed.exception.total_tokens, failed.exception.elapsed_ms), (7, 7))

    def test_budget_is_persistent_and_shared_with_search_and_retries(self):
        database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        model = AsyncMock()
        model.run.return_value = AgentTurn('{"questions":["Which version?"]}')
        with (patch.dict(os.environ, {**_CONFIG, "REPROAGENT_REQUEST_LIMIT": "2"}),
              patch("reproagent.api.main.model_backend", return_value=model),
              TestClient(create_app(database, clarify=None)) as client):
            created = client.post("/api/tasks", json={"prompt": "start"}).json()
            created = settled(client, "/api/tasks/" + created["id"])
            policy = OutboundPolicy.configured(database)
            source = AsyncMock()
            search = TaskSearch(source, policy, created["id"])
            with self.assertRaises(OutboundDenied):
                asyncio.run(search.search("query", limit=1))
            source.search.assert_not_awaited()
            messages = f"/api/tasks/{created['id']}/messages"
            self.assertEqual(client.post(messages, json={"text": "second"}).status_code, 201)
            settled(client, messages.removesuffix("/messages"))
            self.assertEqual(client.post(messages, json={"text": "third"}).status_code, 201)
            base = messages.removesuffix("/messages")
            self.resolve_live(client, base, "extend")
            settled(client, base)
            self.assertNotEqual(client.get(messages).json()[-1]["generation_status"], "failed")
            self.assertEqual(model.run.await_count, 3)
            self.assertEqual(client.get(base + "/consent").json()["used"], 3)
            self.assertEqual(client.get(base + "/consent").json()["limit"], 4)
        with TestClient(create_app(database)) as stub:
            self.assertEqual(stub.post(messages, json={"text": "offline content"}).status_code, 403)
            self.assertNotIn("offline content", stub.get(messages).text)

    def test_public_lookups_leave_room_for_the_draft_and_charge_each_retry(self):
        goal = make_goal(goal=GoalFact(value="pandas CSV Int64", level=FactLevel.CONFIRMED, source_refs=("user",)))
        for limit, fetches in ((4, 0), (5, 1), (6, 2), (7, 2)):
            with self.subTest(limit=limit), TemporaryDirectory() as folder:
                database = Path(folder) / "tasks.sqlite3"
                model = AsyncMock()
                model.run.return_value = AgentTurn(json.dumps({"candidates": [{
                    "candidate_id": "fix", "title": "Set dtype", "steps": ["Use Int64"], "evidence_ids": ["unknown"],
                }]}))
                source = AsyncMock()
                source.fetch.side_effect = lambda url, **page: {"url": url, "excerpt": "Set dtype"}
                source.search.return_value = [{"url": "https://example.org/issue",
                                               "excerpt": "https://example.org/a https://example.org/b"}]
                with (patch.dict(os.environ, {**_CONFIG, "REPROAGENT_REQUEST_LIMIT": str(limit)}),
                      patch("reproagent.api.main.model_backend", return_value=model),
                      TestClient(create_app(database, clarify=None)) as client):
                    task_id = client.post("/api/tasks", json={}).json()["id"]
                    policy = OutboundPolicy.configured(database)
                    agent = ResearchAgent(TaskModel(model, policy, task_id), TaskSearch(source, policy, task_id), AsyncMock())
                    context = RunContext(task_id=task_id, run_id="research", emit_event=AsyncMock())
                    model.run.side_effect = [AgentTurn('{"query":"csv data types"}'), model.run.return_value,
                                             AgentTurn('{"candidates":[]}')]
                    if limit == 7:
                        self.assertTrue(asyncio.run(agent.research(context, goal)).no_solution)
                    else:
                        with self.assertRaises(OutboundDenied):
                            asyncio.run(agent.research(context, goal))
                    self.assertEqual(source.fetch.await_count, fetches)
                    self.assertEqual(source.search.await_count, 1)
                    self.assertEqual(model.run.await_count, 3 if limit == 7 else 2)
                    with self.assertRaises(OutboundDenied):
                        policy.reserve(task_id)

    def test_real_worker_leaves_unapproved_stub_jobs_queued(self):
        database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        with TestClient(create_app(database)) as client:
            task = client.post("/api/tasks", json={"prompt": "目标：private\n实际：a\n预期：b"}).json()
            task = settled(client, "/api/tasks/" + task["id"])
            path = "/api/tasks/" + task["id"]
            goal = client.get(path + "/goal").json()
            response = client.post(path + "/goal/confirm", json={
                "reviewed": {**{k: goal[k] for k in ("version", "content_hash")}, "object_id": goal["goal_id"]},
                "expected_revision": task["revision"],
            })
            self.assertEqual(response.status_code, 200, response.text)
        with (patch.dict(os.environ, _CONFIG),
              patch("reproagent.worker.runtime.sys", SimpleNamespace(platform="linux")),
              patch("reproagent.worker.runtime.shutil.which", return_value="docker"),
              patch.object(Path, "is_socket", return_value=True),
              patch("reproagent.worker.runtime.CommunityResearch") as source):
            self.assertFalse(asyncio.run(real_worker(database).run_once()))
            source.assert_not_called()
        self.assertEqual(JobRepository(database).claim("stub", lease_ms=1000).task_id, task["id"])

    def test_reject_input_overflow_before_confirmation_and_allow_replacement(self):
        database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        with TestClient(create_app(database)) as client:
            task = client.post("/api/tasks", json={}).json()
            path = "/api/tasks/" + task["id"]

            def upload(filename, size):
                return client.post(path + "/attachments", files={"file": (filename, b"a" * size)})

            mb = 1024 * 1024
            self.assertEqual(upload("verification.json", 50).status_code, 400)
            self.assertEqual(upload("sample.csv", 65 * mb).status_code, 413)
            self.assertEqual(upload("sample.csv", 33 * mb).status_code, 201)
            self.assertEqual(upload("other.csv", 32 * mb).status_code, 413)
            self.assertEqual(upload("sample.csv", 32 * mb).status_code, 201)
            self.assertEqual(upload("other.csv", 32 * mb).status_code, 201)
            messages = client.get(path + "/messages").json()
            self.assertEqual(sum(len(msg["attachments"]) for msg in messages), 3)
            self.assertEqual(len(list((database.parent / "artifacts").iterdir())), 3)

    def test_real_assembly_freezes_uploaded_bytes_and_reports_positive_and_negative_controls(self):
        for verified, failures in ((True, 0), (False, 0), (True, 2)):
            with self.subTest(verified=verified, failures=failures), TemporaryDirectory() as folder:
                database = Path(folder) / "tasks.sqlite3"
                configured = {
                    **_CONFIG, "REPROAGENT_MODEL_API_KEY": "research-fixture-key",
                    "REPROAGENT_MODEL": "before-hot-reload",
                    "REPROAGENT_EXECUTION_MODEL_BASE_URL": "https://repair.example.org/v2",
                    "REPROAGENT_EXECUTION_MODEL": "before-execution-hot-reload",
                    "REPROAGENT_EXECUTION_MODEL_API_KEY": "execution-fixture-key",
                }
                calls = []
                repairs = []
                source = AsyncMock()
                source.search.return_value = [{"url": "https://example.org/reference", "excerpt": "Use an integer parser."}]
                instances = []

                def provider(**kwargs):
                    sandbox = FixtureSandbox(**kwargs)
                    sandbox.expected = b"approved failure" if verified else b"different failure"
                    sandbox.syntax_failures = failures
                    instances.append(sandbox)
                    return sandbox

                def respond(prompt):
                    if "Extract goal" in prompt:
                        data = json.loads(prompt.split("Input data:\n", 1)[1])
                        message_id = data["conversation"][-1]["id"]
                        return AgentTurn(json.dumps({"facts": [
                            {"field_path": name, "fact": {"value": value, "level": "confirmed", "source_refs": [message_id]}}
                            for name, value in (("goal", "Preserve uploaded IDs"), ("observed_behavior", "ID parsing breaks"),
                                                ("expected_behavior", "fixed"), ("environment.python", "3.12"),
                                                ("reproduction_steps", "python reproduce.py"),
                                                ("constraints", "Keep Python version"),
                                                ("acceptance_criteria", "Retain empty cells"))
                        ]}))
                    if "_PublicSearch" in prompt:
                        return AgentTurn('{"query":"ID parsing errors"}')
                    if "Propose bounded fixes" in prompt:
                        self.assertNotIn("failure_assertions", prompt.split("Input data:\n", 1)[0])
                        data = json.loads(prompt.split("Input data:\n", 1)[1])
                        objective = data["confirmed_goal"]
                        self.assertEqual(objective["environment"][0]["name"], "python")
                        self.assertIn("python:3.12-slim", data["inventory"])
                        self.assertEqual(data["input"], "print('before')\n")
                        self.assertEqual(objective["reproduction_steps"][0]["value"], "python reproduce.py")
                        self.assertEqual(objective["constraints"][0]["value"], "Keep Python version")
                        self.assertEqual(objective["acceptance_criteria"][0]["value"], "Retain empty cells")
                        self.assertEqual([item["filename"] for item in data["attachments"]], ["reproduce.py", "sample.csv"])
                        return AgentTurn(json.dumps({
                            "candidates": [{"candidate_id": "fix", "title": "Preserve IDs", "steps": ["Update the parser."],
                                            "evidence_ids": [data["source"]]}],
                            "environment_spec": {"base_image": "python:3.12-slim", "cpu_millicores": 1000,
                                                 "memory_bytes": 134217728},
                            "reproduction_steps": ["python reproduce.py"],
                            "proposed_scope": {"writable_paths": ["reproduce.py"]},
                            "oracle": {"path": "oracle.py", "script": "raise SystemExit(1)",
                                       "acceptance_assertions": ["fixed"]},
                        }))
                    if prompt.startswith("Classify the observed sandbox result"):
                        observation = json.loads(prompt.split("\n", 1)[1])
                        self.assertEqual(observation["observed_behavior"], "ID parsing breaks")
                        error = observation["untrusted_output_tail"]["stderr"]
                        self.assertEqual(error, "approved failure" if verified else "different failure")
                        return AgentTurn(json.dumps({
                            "decision": "same" if verified else "different", "reason": "fixture",
                            "stream": "stderr", "excerpt": error,
                        }))
                    raise AssertionError("Unknown prompt")

                def debug(data):
                    repair = json.loads(data["messages"][1]["content"])
                    self.assertEqual(repair["untrusted_baseline_failure"]["excerpt"], "approved failure")
                    self.assertEqual(repair["approved_candidate"]["candidate_id"], "fix")
                    self.assertIn("acceptance_assertions", repair["approved_objective"])
                    self.assertEqual(repair["confirmed_goal"]["goal"]["value"], "Preserve uploaded IDs")
                    self.assertIn("reproduce.py", repair["untrusted_workspace_overview"])
                    self.assertNotIn("conversation", repair)
                    self.assertNotIn("untrusted_workspace_files", repair)
                    self.assertEqual(data["tool_choice"], "auto")
                    repairs.append(data["messages"])
                    if len(repairs) == 1:
                        return tool_message(("read_file", {"path": "reproduce.py"}), ("read_file", {"path": "sample.csv"}))
                    if len(repairs) == 2:
                        self.assertIn("72849", str(data["messages"][-1]))
                        self.assertIn("before", str(data["messages"][-2]))
                    left = failures + 2 - len(repairs)
                    if left < 0:
                        return tool_message(("finish_attempt", {"summary": "Fixed parsing, checks passed"}))
                    before = f"bad_{left+1}(" if left < failures else "print('before')"
                    after = f"bad_{left}(" if left else "print('after')"
                    change = _PATCH.replace("print('before')", before).replace("print('after')", after)
                    return tool_message(("apply_patch", {"patch": change}),
                                        ("exec_cmd", {"argv": ["python", "-I", "-B", "-m", "ast", "./reproduce.py"]}))

                def complete(request, *, timeout):
                    data = json.loads(request.data)
                    prompt = data["messages"][0]["content"]
                    role = "execution" if "approved_candidate" in prompt or "untrusted_output_tail" in prompt else "research"
                    calls.append(role)
                    endpoint, model, key = {
                        "research": ("https://model.example.org/v1", "offline-fixture", "research-fixture-key"),
                        "execution": ("https://repair.example.org/v2", "execution-fixture", "execution-fixture-key"),
                    }[role]
                    self.assertEqual(request.full_url, f"{endpoint}/chat/completions")
                    if failures and "approved_candidate" in prompt:
                        if not repairs:
                            # Switch before the first repair response returns. The same worker/job
                            # must use the new model only when the next repair round begins.
                            url = path + "/model-selection"
                            options = client.get(url).json()
                            choice = next(m for m in options["models"] if m["id"] == "next-repair")
                            updated = client.put(url, headers={
                                "X-ReproAgent-Consent": choice["targets"]["execution"]["scope"],
                            }, json={"role": role, "model_id": choice["id"], "command_id": "while-running",
                                     "expected_selection_revision": options["revision"]})
                            self.assertEqual(updated.status_code, 200, updated.text)
                        else:
                            model = "repair-after-switch"
                    self.assertEqual(data["model"], model)
                    self.assertEqual(request.get_header("Authorization"), f"Bearer {key}")
                    self.assertNotIn("fixture-key", prompt)
                    sleep(0.005)
                    if "approved_candidate" in prompt:
                        message = debug(data)
                    elif role == "execution":
                        message = {"content": respond(prompt).text}
                    else:
                        inputs = json.loads(data["messages"][1]["content"])
                        self.assertEqual(data["tool_choice"], "auto")
                        if "assess_failure" in {tool["function"]["name"] for tool in data["tools"]}:
                            failure, = inputs["failures"]
                            self.assertEqual(failure["stage"], "baseline_reproduction")
                            self.assertEqual(failure["verdict"], "NOT_REPRODUCED")
                            self.assertNotIn("attempt_id", failure)
                            message = tool_message(("assess_failure", {
                                "action": "stop", "reason": "Review the local input first.",
                            }))
                        elif "Extract goal" in prompt:
                            answer = respond(prompt + "Input data:\n" + json.dumps(inputs))
                            message = tool_message(("submit_clarification", json.loads(answer.text)))
                        elif len(data["messages"]) == 2:
                            message = tool_message(
                                ("search_public", {"query": "ID parsing errors"}),
                                ("inspect_environment", {}),
                                ("read_artifact_slice", {"artifact_id": inputs["attachments"][0]["artifact_id"],
                                                        "start": 0, "stop": 100}),
                            )
                        else:
                            outputs = [m["content"].split("\n", 1)[1].rsplit("\n", 1)[0]
                                       for m in data["messages"] if m["role"] == "tool"]
                            inputs.update(source=json.loads(outputs[0])[0]["evidence_id"],
                                          inventory=outputs[1], input=outputs[2])
                            answer = respond(prompt + "Input data:\n" + json.dumps(inputs))
                            message = tool_message(("submit_plan", json.loads(answer.text)))
                    return io.BytesIO(json.dumps({
                        "choices": [{"message": message}],
                        "usage": {"total_tokens": 23 if role == "execution" else 11},
                    }).encode())

                with (patch.dict(os.environ, configured, clear=True),
                      model_transport(complete),
                      patch("reproagent.infrastructure.agent.openai_compatible.build_opener",
                            return_value=SimpleNamespace(open=complete)),
                      patch("reproagent.worker.runtime.sys", SimpleNamespace(platform="linux")),
                      patch("reproagent.worker.runtime.shutil.which", return_value="docker"),
                      patch.object(Path, "is_socket", return_value=True),
                      patch("reproagent.worker.runtime.DockerSandboxProvider", side_effect=provider),
                      patch("reproagent.worker.runtime.host_resources", return_value=HostResources(4000, 2**31, 2**31)),
                      patch("reproagent.worker.runtime.CommunityResearch", return_value=source),
                      TestClient(create_app(database, clarify=None), client=("127.0.0.1", 50000)) as client):
                    worker = real_worker(database)
                    previous = OutboundPolicy.lookup(database).scope
                    saved = client.put("/api/settings/models/research", json={
                        "expected_revision": 1, "provider": "openai-compatible", "credential": "keep",
                        "endpoint": "https://model.example.org/v1", "model": "offline-fixture",
                    })
                    self.assertEqual(saved.status_code, 200)
                    research_scope = OutboundPolicy.lookup(database).scope
                    self.assertNotEqual(previous, research_scope)
                    saved_execution = client.put("/api/settings/models/execution", json={
                        "expected_revision": 1, "provider": "openai-compatible", "credential": "keep",
                        "endpoint": "https://repair.example.org/v2", "model": "execution-fixture",
                    })
                    self.assertEqual(saved_execution.status_code, 200)
                    self.assertEqual(client.get("/api/settings/models/research").json(), saved.json())
                    self.assertNotEqual(research_scope, OutboundPolicy.lookup(database).scope)
                    stale_execution = client.post("/api/tasks", json={"prompt": "no transport"}, headers={"X-ReproAgent-Consent": research_scope})
                    self.assertEqual(stale_execution.status_code, 403)
                    self.assertNotIn("fixture-key", stale_execution.text)
                    stale = client.post("/api/tasks", json={}, headers={"X-ReproAgent-Consent": "stale"})
                    self.assertEqual(stale.status_code, 403)
                    if failures:
                        catalog = client.get("/api/settings/model-catalog").json()["catalog"]
                        execution = next(p for p in catalog["providers"] if p["id"] == "legacy-execution")
                        execution["models"].append({"id": "next-repair", "upstream": "repair-after-switch"})
                        result = client.put("/api/settings/providers/legacy-execution", json={
                            "expected_revision": catalog["revision"], "provider": execution,
                        })
                        self.assertEqual(result.status_code, 200, result.text)
                    self.assertEqual(calls, [])
                    task = client.post("/api/tasks", json={}).json()
                    path = "/api/tasks/" + task["id"]
                    self.assertEqual(client.post(path + "/attachments", files={"file": ("sample.csv", b"id\n1\n")}).status_code, 201)
                    settled(client, path)
                    upload = client.post(path + "/attachments", files={"file": ("sample.csv", _SAMPLE)})
                    self.assertEqual(upload.status_code, 201, upload.text)
                    settled(client, path)
                    attachment = upload.json()["attachments"][0]
                    self.assertEqual(client.post(path + "/attachments",
                        files={"file": ("reproduce.py", b"print('before')\n")}).status_code, 201)
                    settled(client, path)
                    goal = client.get(path + "/goal").json()
                    if failures:
                        update = client.patch(path + "/goal", json={
                            "expected_revision": client.get(path).json()["revision"],
                            "budget": {**goal["budget"], "max_iterations": 3 + failures},
                        })
                        self.assertEqual(update.status_code, 200, update.text)
                        goal = update.json()
                    goal_confirm = client.post(path + "/goal/confirm", json={
                        "reviewed": {**{key: goal[key] for key in ("version", "content_hash")}, "object_id": goal["goal_id"]},
                        "expected_revision": client.get(path).json()["revision"],
                    })
                    self.assertEqual(goal_confirm.status_code, 200, goal_confirm.text)
                    self.assertIsNone(JobRepository(database).claim("stub", lease_ms=1000))
                    self.assertIsNone(JobRepository(database, outbound_scope="other").claim("changed", lease_ms=1000))
                    before_research = client.get(path + "/events").json()["items"][-1]
                    self.assertTrue(asyncio.run(worker.run_once()))
                    plan = client.get(path + "/plan").json()
                    self.assertEqual(plan["verification_oracle"]["failure_assertions"], [])
                    history = client.get(path + "/events", params={"cursor": before_research["event_id"]})
                    self.assertEqual(history.status_code, 200, history.text)
                    events = history.json()["items"]
                    self.assertEqual([event["seq"] for event in events], sorted({event["seq"] for event in events}))
                    progress = [event for event in events if event["type"] == "research.progress"]
                    self.assertIn("source", [item["payload"]["kind"] for item in progress])
                    self.assertEqual([item["payload"]["tool"] for item in progress if item["payload"]["kind"] == "tool"],
                                     ["search_public", "inspect_environment", "read_artifact_slice", "inspect_environment"])
                    self.assertIn("预检", progress[-2]["payload"]["summary"])
                    self.assertEqual(progress[-1]["payload"]["tool"], "inspect_environment")
                    self.assertTrue(all(item["run_id"] is None for item in progress))
                    self.assertNotIn("Use an integer parser", history.text)
                    self.assertEqual(events[-2]["type"], "plan.updated")
                    self.assertEqual(events[-2]["payload"]["version"], plan["reference"])
                    outcome = client.get(path + "/research-outcome").json()
                    self.assertEqual(outcome["status"], "reviewable")
                    self.assertEqual({item["payload"]["job_id"] for item in progress}, {outcome["job_id"]})
                    sample = next(row["artifact"] for row in plan["verification_oracle"]["files"] if row["path"] == "sample.csv")
                    self.assertEqual(sample, {k: attachment[k] for k in ("artifact_id", "sha256", "size_bytes")})
                    # Uploading after review must not alter the frozen input.
                    self.assertEqual(client.post(path + "/attachments", files={"file": ("sample.csv", b"id\n2\n")}).status_code, 201)
                    approved = client.post(path + "/plan/confirm", json={
                        "reviewed": plan["reference"], "selected_candidate_ids": ["fix"],
                        "expected_revision": client.get(path).json()["revision"],
                    })
                    self.assertEqual(approved.status_code, 200, approved.text)
                    self.assertTrue(asyncio.run(worker.run_once()))
                    run_id = approved.json()["task"]["latest_run_id"]
                    budget_response = client.get(path + "/budget")
                    self.assertEqual(budget_response.status_code, 200, budget_response.text)
                    budget = budget_response.json()
                    model_charges = [charge for charge in budget["charges"] if charge["category"] == "model"]
                    if failures:
                        self.assertEqual([c["model_info"]["model"] for c in model_charges
                                          if c["model_info"]["role"] == "execution"],
                                         ["execution-fixture", "execution-fixture"] + ["repair-after-switch"] * 4)
                    expected_tokens = sorted(23 if role == "execution" else 11 for role in calls)
                    self.assertEqual(sorted(charge["amounts"]["tokens"] for charge in model_charges), expected_tokens)
                    self.assertEqual(budget["used"]["tokens"], sum(expected_tokens))
                    self.assertEqual(len({charge["operation_id"] for charge in model_charges}), len(calls))
                    for charge in model_charges:
                        self.assertEqual((charge["status"], charge["measurement"]), ("settled", "actual"))
                        self.assertGreaterEqual(charge["elapsed_ms"], 5)
                    self.assertEqual([charge["run_id"] for charge in model_charges if charge["amounts"]["tokens"] == 23],
                                     [run_id] * (1 + len(repairs)))
                    charges = budget["charges"]
                    self.assertEqual(len({c["reservation_id"] for c in charges}), len(charges))
                    self.assertEqual(len({c["operation_id"] for c in charges}), len(charges))
                    self.assertTrue(all(c["status"] == "settled" for c in charges))
                    self.assertEqual(sum(c["category"] == "search" for c in charges), source.search.await_count)
                    self.assertEqual(budget["used"]["iterations"], len(repairs))
                    if failures:
                        initial, _, retry, corrected, submit = repairs
                        self.assertEqual(initial[1], submit[1])
                        self.assertIn("syntax error 2", retry[-1]["content"])
                        self.assertIn("syntax error 1", next(m["content"] for m in reversed(corrected) if m["role"] == "tool"))
                        log_id = retry[-1]["content"].split('artifact_id="', 1)[1].split('"', 1)[0]
                        archived = client.get(path + "/artifacts/" + log_id)
                        self.assertEqual(archived.status_code, 200)
                        self.assertIn(b"syntax error 2", archived.content)
                    summary = client.get(f"{path}/runs/{run_id}/report")
                    self.assertEqual(summary.status_code, 200, summary.text)
                    verdict = "VERIFIED_CONDITIONAL" if verified else "NOT_REPRODUCED"
                    self.assertEqual(summary.json()["verification"]["verdict"], verdict)
                    report_ref = summary.json()["report"]
                    report_response = client.get(path + "/artifacts/" + report_ref["artifact_id"])
                    self.assertEqual(report_response.status_code, 200, report_response.text)
                    self.assertEqual(sha256(report_response.content).hexdigest(), report_ref["sha256"])
                    report = report_response.json()
                    self.assertEqual(report["run_id"], run_id)
                    self.assertEqual(report["baseline"]["package_version"], approved.json()["task"]["package_version"])
                    patch_bytes = None
                    if verified:
                        stage_rows = EventRepository(database).list_after(task["id"])
                        stages = [item.payload["stage"] for item in stage_rows if item.type == "execution.stage_changed"]
                        self.assertEqual(stages, ["environment_setup", "baseline_reproduction", "solution_execution", "independent_verification"])
                        patch_ref = report["attempts"][0]["patch"]
                        patch_response = client.get(path + "/artifacts/" + patch_ref["artifact_id"])
                        self.assertEqual(patch_response.status_code, 200, patch_response.text)
                        patch_bytes = patch_response.content
                        self.assertEqual(patch_bytes, _PATCH.encode())
                        self.assertEqual(len(patch_bytes), patch_ref["size_bytes"])
                        self.assertEqual(sha256(patch_bytes).hexdigest(), patch_ref["sha256"])
                        other = client.post("/api/tasks", json={}).json()["id"]
                        self.assertEqual(client.get(f"/api/tasks/{other}/artifacts/{patch_ref['artifact_id']}").status_code, 404)
                    else:
                        self.assertEqual(report["attempts"], [])
                    archive = client.get(f"{path}/runs/{run_id}/reproduction-package")
                    self.assertEqual(archive.status_code, 200, archive.text)
                    with ZipFile(io.BytesIO(archive.content)) as zipped:
                        replay = json.loads(zipped.read("replay-plan.json"))
                        assessment = replay["failure_assessment"]
                        self.assertEqual(assessment, report["replay"]["failure_assessment"])
                        self.assertNotIn("original_failure", replay)
                        self.assertEqual(assessment["decision"], "same" if verified else "different")
                        self.assertEqual(assessment["evidence"], report["baseline_logs"][0])
                        if verified:
                            self.assertEqual(assessment["confirmation"], report["baseline_logs"][1])
                            self.assertEqual(replay["expected"]["baseline_reproduction"]["assertions"][0]["id"],
                                             "observed_failure")
                        else:
                            self.assertNotIn("confirmation", assessment)
                            self.assertEqual(len(report["baseline_logs"]), 1)
                        self.assertEqual(report["replay"]["observed_behavior"], "ID parsing breaks")
                        manifest = json.loads(zipped.read("run-manifest.json"))
                        self.assertEqual(manifest["image_digest"], "b" * 64)
                        if manifest["replayable"]:
                            self.assertEqual(manifest["environment_lock"], {
                                "interpreter": "/usr/bin/python3.12", "version": "3.12.10", "packages": [],
                            })
                        self.assertNotIn("image.tar", zipped.namelist())
                        self.assertEqual(zipped.read("artifacts/" + sample["sha256"]), _SAMPLE)
                        self.assertEqual("changes.patch" in zipped.namelist(), verified)
                        if patch_bytes is not None:
                            self.assertEqual(zipped.read("changes.patch"), patch_bytes)
                    self.assertTrue(all(sandbox.closed for sandbox in instances))
                    self.assertEqual(instances[-1].owner.run_id, run_id)
                    if not verified:
                        self.assertEqual(client.get(path).json()["status"], "RESEARCHING")
                        self.assertTrue(asyncio.run(worker.run_once()))
                        waiting = client.get(path).json()
                        self.assertEqual((waiting["status"], waiting["waiting_reason"]), ("WAITING_USER", "research_followup"))
                        analyzed = client.get(path + "/research-outcome").json()
                        self.assertEqual(analyzed["status"], "analyzed")
                        self.assertEqual(analyzed["source_execution"]["run_id"], run_id)
                        history = client.get(path + "/research/versions").json()
                        self.assertTrue(history["can_continue"])
                        self.assertFalse(history["drafts"][0]["confirmable"])
                        self.assertIn(analyzed["warnings"][0], client.get(path + "/messages").json()[-1]["text"])
                        self.assertIsNone(analyzed["source_execution"]["attempt_id"])
                        self.assertEqual(client.get(f"{path}/runs/{run_id}/report").json(), summary.json())
                        self.assertFalse(asyncio.run(worker.run_once()))
                    self.assertIn("research", calls)
                    self.assertEqual(calls.count("execution"), 1 + 3 * int(verified) + failures)
                    for route in ("/events", "/budget", "/messages"):
                        public = client.get(path + route)
                        self.assertEqual(public.status_code, 200)
                        self.assertNotIn("fixture-key", public.text)
                    for path_on_disk in Path(folder).rglob("*"):
                        if path_on_disk.is_file():
                            self.assertNotIn(b"fixture-key", path_on_disk.read_bytes())

    def test_real_worker_publishes_followup_without_creating_an_execution_job(self):
        database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        model = AsyncMock()
        model.run.side_effect = [AgentTurn('{"query":"id parser"}'), AgentTurn('{"questions":["Which parser reads the ID column?"]}')]
        source = AsyncMock()
        source.search.return_value = [{"url": "https://example.org/reference", "excerpt": "Inspect the input."}]
        with (patch.dict(os.environ, _CONFIG),
              patch("reproagent.api.main.model_backend", return_value=model),
              patch("reproagent.worker.runtime.model_backend", return_value=model),
              patch("reproagent.worker.runtime.sys", SimpleNamespace(platform="linux")),
              patch("reproagent.worker.runtime.shutil.which", return_value="docker"),
              patch.object(Path, "is_socket", return_value=True),
              patch("reproagent.worker.runtime.DockerSandboxProvider", side_effect=FixtureSandbox),
              patch("reproagent.worker.runtime.CommunityResearch", return_value=source),
              TestClient(create_app(database, clarify=None)) as client):
            worker = real_worker(database)
            task = client.post("/api/tasks", json={}).json()
            path = f"/api/tasks/{task['id']}"
            goal = client.patch(path + "/goal", json={
                "expected_revision": task["revision"], "goal": "Reproduce the parsing error",
                "observed_behavior": "unexpected ID", "expected_behavior": "unchanged ID",
            }).json()
            goal_ref = {"object_id": goal["goal_id"], "version": goal["version"], "content_hash": goal["content_hash"]}
            confirmation = client.post(path + "/goal/confirm", json={
                "reviewed": goal_ref, "expected_revision": client.get(path).json()["revision"],
            })
            self.assertEqual(confirmation.status_code, 200, confirmation.text)
            self.assertTrue(asyncio.run(worker.run_once()))
            outcome = client.get(path + "/research-outcome").json()
            self.assertEqual(outcome["status"], "needs_input")
            self.assertEqual(outcome["questions"], ["Which parser reads the ID column?"])
            self.assertEqual(outcome["retry_reason"], "additional_context")
            detail = client.get(path).json()
            self.assertEqual(detail["waiting_reason"], "research_followup")
            self.assertEqual(detail["goal_version"], goal_ref)
            self.assertIsNone(detail["latest_run_id"])
            self.assertEqual(client.get(path + "/plan").status_code, 404)
            denied = client.post(path + "/plan/confirm", json={
                "reviewed": goal_ref, "expected_revision": detail["revision"], "selected_candidate_ids": ["unreviewed"],
            })
            self.assertEqual(denied.status_code, 409)
            events = client.get(path + "/events").json()["items"]
            self.assertEqual(events[-2]["type"], "research.outcome")
            self.assertEqual(events[-2]["payload"], {"job_id": outcome["job_id"], "status": "needs_input"})
            self.assertFalse(asyncio.run(worker.run_once()))
