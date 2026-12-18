"""Opt-in integration: real CLI, API, worker and Docker, with a loopback Responses fixture."""

import asyncio
from contextlib import closing
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from reproagent.api.main import create_app
from reproagent.application.orchestrator import TaskOrchestrator
from reproagent.domain.models import CandidateSolution, ExecutionScope, OracleFile, OracleSpec
from reproagent.domain.ports import ResearchResult
from reproagent.infrastructure.agent.outbound import OutboundPolicy
from reproagent.infrastructure.storage import EventRepository, LocalArtifactStore, migrate
from reproagent.infrastructure.storage.database import connect
from reproagent.infrastructure.storage.jobs import JobRepository
from reproagent.infrastructure.storage.task_repository import TaskRepository
from reproagent.worker.runtime import real_worker
from reproagent.worker.service import Worker
from reproagent.worker.workflow import ResearchWork

from test_docker_sandbox_provider import ENVIRONMENT
from test_domain_contracts import BUDGET, NOW, make_goal
from test_task_orchestration import make_plan, review


class Responses(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if self.path != "/v1/responses" or not self.server.steps:
            self.send_error(400)
            return
        action = self.server.steps.pop(0)
        args = {
            "cmd": "python -I -B -m ast ./sample.py", "sandbox_permissions": "require_escalated",
            "justification": "Check syntax of the sample input?",
        } if action == "command" else {
            "cmd": "apply_patch <<'PATCH'\n*** Begin Patch\n*** Add File: demo.txt\n+safe-fixture\n*** End Patch\nPATCH",
        }
        item = {"type": "function_call", "id": "fc1", "call_id": "call1",
                "name": "exec_command", "arguments": json.dumps(args)}
        if action == "assess":
            judgment = {"decision": "same", "reason": "The demo file is missing.",
                        "stream": "stderr", "excerpt": "FileNotFoundError"}
            item = {"type": "message", "id": "msg1", "role": "assistant", "status": "completed",
                    "content": [{"type": "output_text", "text": json.dumps(judgment), "annotations": []}]}
        base = {"id": "resp1", "model": "gpt-5.3-codex", "object": "response"}
        events = [
            {"type": "response.created", "response": {**base, "status": "in_progress", "output": []}},
            {"type": "response.output_item.added", "output_index": 0, "item": item},
            {"type": "response.output_item.done", "output_index": 0, "item": item},
            {"type": "response.completed", "response": {
                **base, "status": "completed", "output": [item],
                "usage": {"input_tokens": 10, "output_tokens": 7, "total_tokens": 17},
            }},
        ]
        body = "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


async def oracle():
    yield b"""import json, sys
from pathlib import Path
file = Path('demo.txt')
baseline = sys.argv[1] == 'baseline'
passed = not file.exists() if baseline else file.read_bytes() == b'safe-fixture\\n'
print(json.dumps({'assertions': [{'id': 'absent' if baseline else 'created', 'passed': passed}]}))
sys.exit(int(not passed))
"""


class FrozenResearch:
    def __init__(self, database):
        self.artifacts = LocalArtifactStore(database)

    async def draft_plan(self, context, goal):
        ref = await self.artifacts.publish(oracle(), media_type="text/x-python")
        async def publish(path, data):
            async def body():
                yield data
            return OracleFile(path=path, artifact=await self.artifacts.publish(body(), media_type="text/plain"))

        manifest = await publish("verification.json", json.dumps({
            "schema_version": 1, "script": "check.py", "inputs": ["sample.py"],
        }).encode())
        sample = await publish("sample.py", b"pass")
        candidate = CandidateSolution(candidate_id="a", title="Add demo", steps=("Create file",), derivation="Fixture")
        draft = make_plan(
            goal, task_id=context.task_id, budget=goal.budget, environment_spec=ENVIRONMENT,
            observed_behavior="The demo file is missing",
            reproduction_steps=("python -I -B -c \"print(open('demo.txt').read())\"",),
            execution_scope=ExecutionScope(writable_paths=("demo.txt",)), candidates=(candidate,), source_evidence=(),
            verification_oracle=OracleSpec(
                files=(OracleFile(path="check.py", artifact=ref), manifest, sample),
                failure_assertions=("absent",), acceptance_assertions=("created",),
            ),
        )
        return ResearchWork("reviewable", ResearchResult(evidence=(), candidates=draft.candidates), draft)


@unittest.skipUnless(os.getenv("REPROAGENT_CODEX_DOCKER_TESTS") == "1", "Requires local Codex CLI and Linux Docker")
class CodexSandboxTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.database = self.root / "tasks.db"
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Responses)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        Thread(target=self.server.serve_forever, daemon=True).start()
        cli = shutil.which("codex")
        self.assertIsNotNone(cli)
        home = self.root / "home"
        home.mkdir()
        (home / "config.toml").write_text(f"""model_provider = "fixture"
model = "gpt-5.3-codex"
web_search = "disabled"
check_for_update_on_startup = false
[analytics]
enabled = false
[model_providers.fixture]
name = "fixture"
base_url = "http://127.0.0.1:{self.server.server_port}/v1"
wire_api = "responses"
requires_openai_auth = false
request_max_retries = 0
stream_max_retries = 0
""")
        env = {k: os.environ[k] for k in ("PATH", "WSL_DISTRO_NAME", "WSL_INTEROP", "WSLENV") if k in os.environ}
        env.update(
            CODEX_HOME=str(home), HOME=str(home), REPROAGENT_CODEX_EXECUTABLE=cli,
            REPROAGENT_MODEL_BACKEND="codex", REPROAGENT_REQUEST_LIMIT="5", REPROAGENT_API_MODE="real",
            NO_PROXY="127.0.0.1", HTTPS_PROXY="http://127.0.0.1:1", HTTP_PROXY="http://127.0.0.1:1",
        )
        self.enterContext(patch.dict(os.environ, env, clear=True))
        migrate(self.database)
        with closing(connect(self.database)) as db:
            db.execute("INSERT INTO tasks (task_id, created_at, updated_at) VALUES ('t1', 0, 0)")
        tasks = TaskRepository(self.database)
        orchestrator = TaskOrchestrator(tasks)
        goal = make_goal(task_id="t1", budget=BUDGET.model_copy(update={
            "max_execution_ms": 120_000, "sandbox_ttl_ms": 150_000, "max_cost_usd_micros": None,
        }))
        task = tasks.commit_transition("t1", 0, goal, at=NOW).task
        orchestrator.confirm_goal("t1", review(task, goal))
        worker = Worker(JobRepository(self.database), tasks, EventRepository(self.database), FrozenResearch(self.database))
        self.assertTrue(await worker.run_once())
        task = tasks.get_task("t1")
        orchestrator.confirm_plan("t1", review(task, tasks.get_plan_draft("t1")), ("a",))
        policy = OutboundPolicy.configured(self.database)
        with closing(connect(self.database)) as db:
            policy.grant(db, "t1")

    async def exercise(self, steps):
        self.server.steps = ["assess", *(kind for kind, _ in steps)]
        worker = real_worker(self.database)
        running = asyncio.create_task(worker.run_once())
        url = "/api/tasks/t1"
        try:
            for kind, action in steps:
                with TestClient(create_app(self.database, clarify=None)) as api:
                    async with asyncio.timeout(90):
                        while not running.done():
                            pending = [i for i in api.get(url + "/approvals").json() if i["status"] == "pending"]
                            if pending:
                                break
                            await asyncio.sleep(0.1)
                        else:
                            await running
                            self.fail(f"Missing {kind} approval: {api.get(url + '/events').text[-1400:]}")
                item, = pending
                self.assertEqual(item["source"], "codex")
                self.assertEqual(bool(item["artifacts"]), kind == "file")
                endpoint = url + "/approvals/" + item["request_id"] + "/decision"
                cmd = {"expected_revision": item["revision"], "action": action, "command_id": kind, "reason": "drill"}
                with TestClient(create_app(self.database, clarify=None)) as restarted:
                    response = restarted.post(endpoint, json=cmd)
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual(restarted.post(endpoint, json=cmd).json(), response.json())
            self.assertTrue(await running)
        finally:
            if not running.done():
                running.cancel()
                await asyncio.gather(running, return_exceptions=True)
        with TestClient(create_app(self.database, clarify=None)) as api:
            task = api.get(url).json()
            allowed = steps[-1][1] == "allow"
            self.assertEqual(task["status"], "COMPLETED" if allowed else "FAILED")
            bill = api.get(url + "/budget").json()
            self.assertEqual(self.server.steps, [])
            self.assertEqual(bill["used"]["tokens"], 17 * (1 + len(steps)))
            self.assertTrue(all(c["status"] == "settled" for c in bill["charges"]))
            self.assertEqual(len({c["operation_id"] for c in bill["charges"]}), len(bill["charges"]))
            self.assertEqual(len({c["reservation_id"] for c in bill["charges"]}), len(bill["charges"]))
            logs = [e["payload"]["message"] for e in api.get(url + "/events").json()["items"] if e["type"] == "log"]
            self.assertEqual(logs.count("codex host request cancelled"), len(steps))
            for kind, tool in (("command", "exec_cmd"), ("file", "apply_patch")):
                self.assertEqual(logs.count(f"execution {tool} completed"), steps.count((kind, "allow")))
        with closing(connect(self.database)) as db:
            dispatches = db.execute("SELECT value_json FROM settings WHERE key GLOB 'dispatch:approval:*'").fetchall()
            self.assertEqual(len(dispatches), sum(action == "allow" for _, action in steps))
            for (value,) in dispatches:
                dispatch = json.loads(value)
                self.assertEqual(dispatch["run_id"], task["latest_run_id"])
                self.assertGreaterEqual(dispatch["wait_ms"], 0)
                self.assertEqual(len(dispatch["result_sha256"]), 64)
            self.assertEqual(db.execute("SELECT count(*) FROM sandboxes WHERE status<>'DESTROYED'").fetchone()[0], 0)
            if allowed:
                self.assertEqual(db.execute("SELECT verification_verdict FROM runs").fetchone()[0], "VERIFIED_CONDITIONAL")

    async def test_allow_command_then_file(self):
        await self.exercise([("command", "allow"), ("file", "allow")])

    async def test_deny_command(self):
        await self.exercise([("command", "deny")])

    async def test_deny_file(self):
        await self.exercise([("file", "deny")])
