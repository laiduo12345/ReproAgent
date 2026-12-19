import asyncio
import io
import json
import socket
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Barrier, Event, Thread
from time import monotonic, sleep
from unittest.mock import AsyncMock, patch
from zipfile import ZipFile

import httpx
import uvicorn
from fastapi.testclient import TestClient
from fastmcp import Client
from fastmcp.exceptions import ToolError

from reproagent.api.main import create_app
from reproagent.application.agents.research import ResearchAgent
from reproagent.application.clarification import clarify_offline
from reproagent.domain.models import GoalCardVersion, GoalFact, canonical_json_sha256
from reproagent.domain.ports import ClarificationResult, FactUpdate, RunContext, RunnerError, RunnerEvent
from reproagent.infrastructure.agent.adapters import AgentTurn
from reproagent.infrastructure.mcp.gateway import PolicyGuard, ToolGateway
from reproagent.infrastructure.mcp.research import create_research_server
from reproagent.infrastructure.search.importer import PublicDiscussionImporter
from reproagent.infrastructure.storage.database import connect
from reproagent.infrastructure.storage import EventRepository, LocalArtifactStore
from reproagent.infrastructure.storage.jobs import JobRepository
from reproagent.infrastructure.storage.task_repository import TaskRepository
from reproagent.worker.__main__ import stub_worker
from reproagent.worker.service import Worker
from reproagent.worker.workflow import Workflow

from wait_clarification import settled


_PROMPT = "目标：复现 pandas CSV 类型推断\n实际：id 列读成 float64\n预期：id 列读成 Int64"


def _goal_review(goal, task):
    return {
        "reviewed": {"object_id": goal["goal_id"], "version": goal["version"], "content_hash": goal["content_hash"]},
        "expected_revision": task["revision"],
    }


def _run_worker(database):
    return subprocess.run(
        [sys.executable, "-m", "reproagent.worker", "--mode", "stub", "--db-path", str(database), "--once"],
        capture_output=True, encoding="utf-8", errors="replace", timeout=20, check=True,
    )


class TaskApiTests(unittest.TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"

    def _app_client(self, **kwargs):
        return self.enterContext(TestClient(create_app(self.database, **kwargs)))

    def _create(self, client, prompt=None):
        response = client.post("/api/tasks", json={"prompt": prompt} if prompt else {})
        self.assertEqual(response.status_code, 201, response.text)
        task = response.json()
        path = f"/api/tasks/{task['id']}"
        return (settled(client, path) if prompt else task), path

    def test_staging_is_scoped_and_creates_one_message(self):
        client = self._app_client()
        _, path = self._create(client)
        _, other = self._create(client)
        tokens = []
        for name in ("a.log", "b.txt"):
            reply = client.post(path + "/uploads", files={"file": (name, name.encode())})
            self.assertEqual(reply.status_code, 201, reply.text)
            tokens.append(reply.json()["upload_id"])
        self.assertEqual(client.get(path + "/messages").json(), [])
        payload = {"attachment_ids": tokens, "text": _PROMPT}
        self.assertEqual(client.post(other + "/messages", json=payload).status_code, 400)
        response = client.post(path + "/messages", json=payload)
        self.assertEqual(response.status_code, 201, response.text)
        settled(client, path)
        files = response.json()["attachments"]
        self.assertEqual(len(files), 2)
        for item in files:
            data = client.get(path + "/artifacts/" + item["artifact_id"])
            self.assertEqual(data.content, item["filename"].encode())
        self.assertEqual(client.post(path + "/messages", json=payload).status_code, 400)
        self.assertEqual(len([m for m in client.get(path + "/messages").json() if m["role"] == "user"]), 1)

    def test_budget_defaults_are_fixed_at_creation_across_restarts_and_both_first_card_paths(self):
        endpoint = "/api/settings/defaults"
        with TestClient(create_app(self.database)) as api:
            initial = api.get(endpoint).json()
            self.assertEqual(initial["resources"], {
                "cpu_millicores": 2000, "memory_bytes": 4 << 30, "disk_bytes": 20 << 30,
            })
            self.assertEqual(initial["budget"], {
                "max_record_bytes": 2 << 30, "max_search_rounds": 100, "max_iterations": 300, "max_execution_ms": 21_600_000,
                "sandbox_ttl_ms": 21_600_000, "max_tokens": 100_000_000, "max_cost_usd_micros": None,
            })
            _, old = self._create(api)
            _, legacy = self._create(api)
            with closing(connect(self.database)) as db:
                db.execute("DELETE FROM settings WHERE key=?", ("budget:" + legacy.split("/")[-1],))
            changed = {**initial["budget"], "max_execution_ms": 1009, "max_tokens": 0, "max_cost_usd_micros": 0}
            saved = api.put(endpoint, json={"expected_revision": initial["revision"], "budget": changed})
            self.assertEqual(saved.status_code, 200, saved.text)
            self.assertEqual(saved.json(), {"revision": initial["revision"] + 1, "budget": changed,
                                            "resources": initial["resources"]})
        with TestClient(create_app(self.database)) as api:
            self.assertEqual(api.get(endpoint).json(), saved.json())
            _, new = self._create(api)
            _, prompted = self._create(api, _PROMPT)
            self.assertEqual(api.get(prompted + "/goal").json()["budget"], changed)
            api.put(endpoint, json={"expected_revision": saved.json()["revision"],
                                    "budget": {**changed, "max_cost_usd_micros": 1}})
            for path in (old, legacy):
                self.assertEqual(api.post(path + "/messages", json={"text": _PROMPT}).status_code, 201)
            self.assertEqual(api.get(old + "/goal").json()["budget"], initial["budget"])
            self.assertEqual(api.get(legacy + "/goal").json()["budget"], {
                "max_search_rounds": 3, "max_iterations": 2, "max_execution_ms": 120_000,
                "sandbox_ttl_ms": 300_000, "max_tokens": 20_000, "max_cost_usd_micros": None,
            })
            goal = api.patch(new + "/goal", json={"expected_revision": 0, "goal": "CSV"}).json()
            self.assertEqual(goal["budget"], changed)
            self.assertEqual(api.delete(new).status_code, 204)
            with closing(connect(self.database)) as db:
                self.assertIsNone(db.execute("SELECT 1 FROM settings WHERE key=?", ("budget:" + new.split("/")[-1],)).fetchone())
            self.assertEqual(api.get(prompted + "/goal").json()["budget"], changed)

    def test_public_input_trees_share_disk_with_staged_uploads_and_plan_review(self):
        from reproagent.application.public_inputs import Materials
        from reproagent.domain.models import PublicInput
        from reproagent.infrastructure.inputs.transport import parse_command

        api = self._app_client()
        task, path = self._create(api, _PROMPT)
        goal = api.get(path + "/goal").json()
        self.assertEqual(api.post(path + "/goal/confirm", json=_goal_review(goal, task)).status_code, 200)
        _run_worker(self.database)
        store = LocalArtifactStore(self.database)
        materials = Materials(self.database, store, task["id"])
        materials.context = RunContext(task_id=task["id"], run_id="research", emit_event=AsyncMock())

        async def blob(size):
            async def data():
                yield bytes(size)
            return await store.publish(data(), media_type="application/octet-stream")

        def usage():
            return api.get(path + "/resources").json()["disk_used_bytes"]

        before = usage()
        refs = [asyncio.run(blob(size)) for size in (2 << 20, 512, 128, 64)]
        item = PublicInput(target="sample", source="https://example.org/sample", purpose="test",
                           archive=refs[0], parents=(refs[1],), file_manifest=refs[2], recipe=refs[3],
                           file_count=1, unpacked_bytes=2 << 20, selected=False)
        for key in ("original", "also-referenced"):
            materials.save(key, status="ready", target=item.target, source=item.source,
                           purpose=item.purpose, item=item.model_dump(mode="json"))
        self.assertEqual(usage() - before, sum(ref.size_bytes for ref in refs))
        snap = api.get(path + "/resources").json()
        review = {"expected_revision": snap["revision"], "reviewed": snap["reviewed"]}
        update = {**review, "command_id": "disk", "resources": {**snap["effective"], "disk_bytes": 1 << 20}}
        refused = api.patch(path + "/resources", json=update)
        self.assertEqual(refused.status_code, 409)
        self.assertEqual(refused.json()["detail"]["code"], "disk_in_use")
        update["resources"]["disk_bytes"] = 3 << 20
        self.assertEqual(api.patch(path + "/resources", json={**update, "command_id": "larger"}).status_code, 200)
        self.assertEqual(api.post(path + "/uploads", files={"file": ("big", bytes(1 << 20))}).status_code, 413)
        self.assertEqual(api.post(path + "/uploads", files={"file": ("tiny", bytes(512 << 10))}).status_code, 201)
        request = parse_command(["curl", "--fail", "--output", "b", "https://example.org/b"], False, "")
        with patch.object(materials, "build", AsyncMock(return_value=(None, {"files": 0}))) as build:
            asyncio.run(materials.obtain(request, "test", False))
        self.assertEqual(build.await_args.args[3], (3 << 20) - usage())
        self.assertLess(build.await_args.args[3], 512 << 10)

    def test_resource_defaults_review_and_execution_are_bound_to_one_version(self):
        api = self._app_client()
        settings = "/api/settings/defaults"
        defaults = api.get(settings).json()
        limits = {"cpu_millicores": 500, "memory_bytes": 512 << 20, "disk_bytes": 512 << 20}
        body = {"expected_revision": defaults["revision"], "budget": defaults["budget"], "resources": limits}
        for key, invalid in (("cpu_millicores", 0), ("memory_bytes", True), ("disk_bytes", -1)):
            response = api.put(settings, json={**body, "resources": {**limits, key: invalid}})
            self.assertEqual(response.status_code, 422)
        caps = api.get("/api/resources/capabilities").json()
        self.assertGreater(caps["disk_total_bytes"], 0)
        too_large = {**limits, "disk_bytes": caps["disk_total_bytes"] + 1}
        refused = api.put(settings, json={**body, "resources": too_large})
        self.assertEqual(refused.status_code, 422)
        self.assertEqual(refused.json()["detail"]["code"], "host_capacity")
        self.assertEqual(api.put(settings, json=body).json()["resources"], limits)
        task, path = self._create(api, _PROMPT)
        _, other = self._create(api)
        # A test DB may live on a tmpfs smaller than the initial 20 GiB suggestion.
        replacement = {"cpu_millicores": 250, "memory_bytes": 256 << 20, "disk_bytes": 256 << 20}
        body.update(expected_revision=defaults["revision"] + 1, resources=replacement)
        self.assertEqual(api.put(settings, json=body).status_code, 200)
        _, newest = self._create(api)
        self.assertEqual(api.get(newest + "/resources").json()["initial"], replacement)
        goal = api.get(path + "/goal").json()
        self.assertEqual(api.post(path + "/goal/confirm", json=_goal_review(goal, task)).status_code, 200)
        _run_worker(self.database)
        draft = api.get(path + "/plan").json()
        status = api.get(path + "/resources").json()
        self.assertEqual(status["effective"], limits)
        self.assertEqual({k: draft["environment_spec"][k] for k in limits}, limits)
        review = {"expected_revision": status["revision"], "reviewed": draft["reference"]}
        custom = {"cpu_millicores": 750, "memory_bytes": 768 << 20, "disk_bytes": 768 << 20}
        update = {**review, "command_id": "edit-resources", "resources": custom}
        uploaded = api.post(path + "/uploads", files={"file": ("log.bin", bytes(1 << 20))})
        self.assertEqual(uploaded.status_code, 201)
        refused = api.patch(path + "/resources", json={**update, "resources": {**custom, "disk_bytes": 1 << 20}})
        self.assertEqual(refused.status_code, 409)
        self.assertEqual(refused.json()["detail"]["code"], "disk_in_use")
        response = api.patch(path + "/resources", json=update)
        self.assertEqual(response.status_code, 200, response.text)
        updated = response.json()
        self.assertEqual(api.patch(path + "/resources", json=update).json(), updated)
        self.assertEqual(api.patch(path + "/resources", json={**update, "command_id": "stale"}).status_code, 409)
        self.assertEqual(updated["initial"], limits)
        self.assertEqual(api.get(other + "/resources").json()["effective"], limits)
        self.assertEqual(api.get(settings).json()["resources"], replacement)
        history = api.get(path + "/research/versions").json()["drafts"]
        self.assertEqual([item["confirmable"] for item in history], [True, False])
        self.assertEqual(history[0]["draft"]["reference"], updated["reviewed"])
        self.assertEqual(history[1]["draft"], draft)
        selected = [draft["candidates"][0]["candidate_id"]]
        review["selected_candidate_ids"] = selected
        self.assertEqual(api.post(path + "/plan/confirm", json=review).status_code, 409)
        review.update(reviewed=updated["reviewed"], expected_revision=updated["revision"])
        confirmed = api.post(path + "/plan/confirm", json=review)
        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        run = confirmed.json()["task"]["latest_run_id"]
        self.assertEqual(api.patch(path + "/resources", json={**update, "command_id": "late"}).status_code, 409)
        _run_worker(self.database)
        detail = api.get(path + "/runs/" + run).json()
        self.assertEqual(detail["status"], "FINISHED", detail)
        self.assertEqual({k: detail["resources"][k] for k in limits}, custom)
        self.assertGreater(detail["resources"]["peak_disk"], 0)

    def test_default_budget_updates_are_atomic_and_validate_wire_units(self):
        client = self._app_client()
        path = "/api/settings/defaults"
        initial = client.get(path).json()
        for field, value in (("max_search_rounds", -1), ("max_execution_ms", 1.2), ("sandbox_ttl_ms", 0),
                             ("max_cost_usd_micros", 2**53), ("max_tokens", True)):
            invalid = {**initial["budget"], field: value}
            self.assertEqual(client.put(path, json={"expected_revision": initial["revision"], "budget": invalid}).status_code, 422)
        self.assertEqual(client.get(path).json(), initial)
        barrier = Barrier(2)

        def save(rounds):
            barrier.wait(timeout=5)
            return client.put(path, json={"expected_revision": initial["revision"],
                                          "budget": {**initial["budget"], "max_search_rounds": rounds}})

        with ThreadPoolExecutor(max_workers=2) as pool:
            winner, loser = sorted(pool.map(save, (0, 7)), key=lambda response: response.status_code)
        self.assertEqual((winner.status_code, loser.status_code), (200, 409))
        self.assertEqual(loser.json()["detail"]["code"], "budget_revision_conflict")
        self.assertEqual(client.get(path).json(), winner.json())

    def test_openapi_does_not_initialize_storage(self):
        schema = create_app(self.database).openapi()
        self.assertFalse(self.database.exists())
        self.assertIn("/api/tasks/{id}/attachments", schema["paths"])
        self.assertIn("/api/tasks/{id}/imports", schema["paths"])

    def test_blank_task_to_report_via_independent_workers(self):
        client = self._app_client()
        task, path = self._create(client)
        self.assertEqual(task["status"], "CREATED")
        self.assertIsNone(client.get(path + "/progress").json())
        self.assertEqual(client.get(path + "/goal").status_code, 404)

        upload = client.post(path + "/attachments", files={"file": ("sample.csv", b"id\n1\n", "text/csv")})
        self.assertEqual(upload.status_code, 201, upload.text)
        attachment = upload.json()["attachments"][0]
        artifact_path = "/artifacts/" + attachment["artifact_id"]
        response = client.get(path + artifact_path)
        self.assertEqual(response.content, b"id\n1\n")
        self.assertTrue(response.headers["Content-Disposition"].startswith('attachment; filename="sample.csv"'))

        reply = client.post(path + "/messages", json={"text": _PROMPT})
        self.assertEqual(reply.status_code, 201, reply.text)
        goal = client.get(path + "/goal").json()
        self.assertEqual(goal["observed_behavior"]["value"], "id 列读成 float64")
        self.assertEqual(goal["expected_behavior"]["source_refs"], [reply.json()["message_id"]])
        self.assertEqual(client.get("/api/tasks", params={"search": "PANDAS"}).json()[0]["id"], task["id"])
        self.assertEqual(client.get("/api/dashboard/summary").json()["waiting_confirmation"], 1)

        review = _goal_review(goal, client.get(path).json())
        bad_hash = {**review, "reviewed": {**review["reviewed"], "content_hash": "f" * 64}}
        stale = client.post(path + "/goal/confirm", json=bad_hash)
        self.assertEqual(stale.json()["detail"]["code"], "stale_confirmation")
        self.assertEqual(client.get("/api/dashboard/summary").json()["queued"], 0)
        confirmed = client.post(path + "/goal/confirm", json=review)
        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        self.assertEqual(confirmed.json()["confirmation"]["channel"], "button")
        self.assertEqual(client.delete(path).status_code, 409)
        self.assertEqual(client.post(path + "/goal/confirm", json=review).status_code, 409)
        self.assertEqual(client.get("/api/dashboard/summary").json()["queued"], 1)

        _run_worker(self.database)
        waiting = client.get(path).json()
        self.assertEqual(waiting["waiting_reason"], "confirm_package")
        plan_response = client.get(path + "/plan")
        self.assertEqual(plan_response.status_code, 200, plan_response.text)
        plan = plan_response.json()
        plan_review = {"reviewed": plan["reference"], "expected_revision": waiting["revision"]}
        bad = client.post(path + "/plan/confirm", json={**plan_review, "selected_candidate_ids": ["missing"]})
        self.assertEqual(bad.json()["detail"]["code"], "confirmation_conflict")
        confirmed = client.post(path + "/plan/confirm", json={
            **plan_review, "selected_candidate_ids": [plan["candidates"][0]["candidate_id"]],
        })
        self.assertEqual(confirmed.status_code, 200, confirmed.text)
        task = confirmed.json()["task"]
        run_id = task["latest_run_id"]
        run = f"/runs/{run_id}"
        self.assertEqual(client.get(path + run + "/report").status_code, 404)
        self.assertEqual(client.get(path + "/progress").json()["status"], "QUEUED")
        _run_worker(self.database)

        restarted = self._app_client()
        self.assertEqual(restarted.get(path).json()["status"], "COMPLETED")
        self.assertEqual(restarted.get(path + "/progress").json()["stage"], "independent_verification")
        report = restarted.get(path + run + "/report").json()
        self.assertEqual(report["verification"]["verdict"], "INCONCLUSIVE")
        report_file = restarted.get(path + "/artifacts/" + report["report"]["artifact_id"])
        self.assertEqual(report_file.status_code, 200)
        self.assertIn('filename="report.json"', report_file.headers["Content-Disposition"])
        archive = restarted.get(path + run + "/reproduction-package")
        self.assertEqual(archive.status_code, 200)
        self.assertEqual(archive.headers["Content-Type"], "application/zip")
        with ZipFile(io.BytesIO(archive.content)) as files:
            self.assertIn("manifest.json", files.namelist())
            self.assertIsNone(files.testzip())
        _, other = self._create(restarted)
        self.assertEqual(restarted.get(other + artifact_path).status_code, 404)
        self.assertEqual(restarted.get(other + run + "/report").status_code, 404)
        self.assertEqual(restarted.get(other + run + "/reproduction-package").status_code, 404)

    def test_goal_edit_and_explicit_conversation_confirmation(self):
        client = self._app_client()
        task, path = self._create(client, "CSV 中 id 列读成 float64")
        goal = client.get(path + "/goal").json()
        review = _goal_review(goal, task)
        self.assertEqual(client.post(path + "/goal/confirm", json=review).status_code, 409)
        without_review = client.post(path + "/messages", json={"text": "确认目标"})
        self.assertEqual(without_review.status_code, 201)
        self.assertIsNone(settled(client, path)["goal_version"])
        reply = client.get(path + "/messages").json()[-1]["text"]
        self.assertIn("请补充预期结果", reply)
        self.assertNotIn("点击", reply)
        edited = client.patch(path + "/goal", json={
            "expected_revision": client.get(path).json()["revision"], "expected_behavior": "id 列应为 Int64",
        })
        self.assertEqual(edited.status_code, 200, edited.text)
        self.assertGreater(edited.json()["version"], goal["version"])
        stale = client.post(path + "/messages", json={"text": "确认目标", "reviewed_goal": review})
        self.assertEqual(stale.json()["detail"]["code"], "stale_confirmation")
        review = _goal_review(edited.json(), client.get(path).json())
        response = client.post(path + "/messages", json={"text": "确认目标", "reviewed_goal": review})
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(client.get(path).json()["status"], "RESEARCHING")
        with closing(connect(self.database)) as db:
            self.assertEqual(db.execute("SELECT channel FROM confirmations").fetchall(), [("conversation",)])
        self.assertEqual(client.patch(path + "/goal", json={
            "expected_revision": client.get(path).json()["revision"], "expected_behavior": "new",
        }).status_code, 409)

    def test_extended_goal_patch_preserves_evidence_order_and_unknowns(self):
        async def clarify(context, messages, *, goal):
            source = messages[-1].message_id
            return ClarificationResult(fact_updates=tuple(
                FactUpdate(field_path=field, fact=GoalFact(value=value, level="inferred", source_refs=(source,)))
                for field, value in (
                    ("goal", "CSV"), ("environment.python", "3.12"), ("reproduction_steps", "读取"),
                    ("observed_behavior", "float64"), ("expected_behavior", "Int64"),
                )
            ))

        client = self._app_client(clarify=clarify)
        task, path = self._create(client, _PROMPT)
        original = client.get(path + "/goal").json()
        self.assertNotIn("independent_acceptance", original)
        legacy = {k: v for k, v in original.items() if k not in {"created_at", "content_hash"}}
        self.assertEqual(original["content_hash"], canonical_json_sha256(legacy))
        budget = {**original["budget"], "max_tokens": 0, "max_cost_usd_micros": 0}
        update = {
            "expected_revision": task["revision"], "goal": "CSV", "research_mode": "specified",
            "specified_solution": "  使用 dtype  ", "budget": budget,
            "environment": [{"name": "python", "value": "3.12"}, {"name": "pandas", "value": None}],
            "reproduction_steps": ["准备数据", "读取", "读取"], "constraints": [None, "禁止联网"],
            "acceptance_criteria": ["保留空值", "输出 Int64"],
        }
        response = client.patch(path + "/goal", json=update)
        self.assertEqual(response.status_code, 200, response.text)
        edited = response.json()
        self.assertEqual(edited, client.get(path + "/goal").json())
        self.assertTrue(GoalCardVersion.model_validate(edited).has_valid_digest())
        self.assertEqual(edited["version"], original["version"] + 1)
        self.assertEqual(edited["budget"], budget)
        self.assertEqual(edited["specified_solution"], "使用 dtype")
        self.assertEqual(edited["goal"], original["goal"])
        self.assertEqual(edited["environment"][0], original["environment"][0])
        self.assertEqual(edited["environment"][1]["level"], "unknown")
        self.assertEqual(edited["constraints"][0]["level"], "unknown")
        self.assertEqual(edited["reproduction_steps"][1], original["reproduction_steps"][0])
        message = client.get(path + "/messages").json()[-1]
        self.assertIn("保留空值", message["text"])
        self.assertIn("沙箱保留时长", message["text"])
        self.assertIn("费用上限 0 美元", message["text"])
        self.assertNotRegex(message["text"], "微美元|TTL| ms")
        for fact in [edited["reproduction_steps"][2], edited["constraints"][1], *edited["acceptance_criteria"]]:
            self.assertEqual(fact["source_refs"], [message["message_id"]])
            self.assertEqual(fact["level"], "confirmed")
        self.assertEqual(client.patch(path + "/goal", json=update).status_code, 409)
        changed = client.patch(path + "/goal", json={
            "expected_revision": task["revision"] + 1, "expected_behavior": "新的预期",
            "research_mode": "auto_discover", "constraints": [], "environment": [],
        }).json()
        self.assertIsNone(changed["specified_solution"])
        self.assertEqual(changed["acceptance_criteria"], edited["acceptance_criteria"])
        self.assertEqual(changed["constraints"], [])
        self.assertEqual(changed["environment"], [])
        self.assertEqual(changed["budget"], budget)
        review = _goal_review(changed, client.get(path).json())
        self.assertEqual(client.post(path + "/goal/confirm", json=review).status_code, 200)
        self.assertEqual(client.patch(path + "/goal", json={
            "expected_revision": client.get(path).json()["revision"], "budget": original["budget"],
        }).status_code, 409)
        self.assertEqual(client.get(path + "/goal").json(), changed)

    def test_explicit_criteria_remain_independent_even_when_equal_to_the_initial_expectation(self):
        client = self._app_client()
        task, path = self._create(client)
        first = client.patch(path + "/goal", json={
            "expected_revision": task["revision"], "expected_behavior": "Int64",
            "acceptance_criteria": ["Int64"], "observed_behavior": "float64",
        }).json()
        self.assertEqual(first["acceptance_criteria"], [first["expected_behavior"]])
        self.assertEqual(client.post(path + "/messages", json={"text": "预期：不丢精度"}).status_code, 201)
        later = client.get(path + "/goal").json()
        self.assertEqual(later["expected_behavior"]["value"], "不丢精度")
        self.assertEqual(later["acceptance_criteria"], first["acceptance_criteria"])

    def test_invalid_or_racing_goal_edits_do_not_leave_partial_writes(self):
        client = self._app_client()
        task, path = self._create(client, _PROMPT)
        revision = {"expected_revision": task["revision"]}
        original = client.get(path + "/goal").json()
        messages = client.get(path + "/messages").json()
        events = client.get(path + "/events").json()["items"]
        for invalid in (
            {}, {"acceptance_criteria": []}, {"research_mode": "specified"},
            {"research_mode": "auto_discover", "specified_solution": "x"},
            {"research_mode": "specified", "specified_solution": " "},
            {"constraints": [{"value": "fake", "level": "confirmed", "source_refs": ["other"]}]},
            {"environment": [{"name": "py", "value": "3"}, {"name": " py ", "value": None}]},
            {"budget": {**original["budget"], "max_execution_ms": 0}},
        ):
            with self.subTest(invalid=invalid):
                self.assertEqual(client.patch(path + "/goal", json={**revision, **invalid}).status_code, 422)
        self.assertEqual(client.get(path + "/goal").json(), original)
        self.assertEqual(client.get(path + "/messages").json(), messages)
        self.assertEqual(client.get(path + "/events").json()["items"], events)
        barrier = Barrier(2)

        def edit(fields):
            barrier.wait(timeout=5)
            return client.patch(path + "/goal", json={**revision, **fields})

        with ThreadPoolExecutor(max_workers=2) as pool:
            edits = list(pool.map(edit, [{"budget": original["budget"]}, {"research_mode": "auto_discover"}]))
        self.assertEqual(sorted(r.status_code for r in edits), [200, 409])
        self.assertEqual(len(client.get(path + "/messages").json()), len(messages) + 1)
        self.assertEqual(client.get(path).json()["revision"], task["revision"] + 1)
        emitted = client.get(path + "/events").json()["items"][len(events):]
        self.assertEqual([e["type"] for e in emitted], ["message.added", "goal.updated", "task.status_changed"])

    def test_later_input_preserves_earlier_facts_when_clarification_overlaps(self):
        started = Event()
        finish = Event()

        async def clarify(context, messages, *, goal):
            if messages[-1].text == "实际：id 列变成 float64":
                started.set()
                if not await asyncio.to_thread(finish.wait, 5):
                    raise TimeoutError("The test did not release the first clarification.")
            return await clarify_offline(context, messages, goal=goal)

        client = self._app_client(clarify=clarify)
        _, path = self._create(client, "目标：复现 CSV 类型推断")
        self.assertEqual(client.get(path).json()["status"], "CREATED")
        with ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(client.post, path + "/messages", json={"text": "实际：id 列变成 float64"})
            try:
                self.assertTrue(started.wait(5))
                second = client.post(path + "/messages", json={"text": "预期：id 列保持 Int64"})
                self.assertEqual(second.status_code, 201, second.text)
            finally:
                finish.set()
            self.assertEqual(pending.result(timeout=5).status_code, 201)
        goal = client.get(path + "/goal").json()
        self.assertEqual(goal["observed_behavior"]["value"], "id 列变成 float64")
        self.assertEqual(goal["expected_behavior"]["value"], "id 列保持 Int64")
        self.assertEqual(client.get(path).json()["waiting_reason"], "confirm_goal")

    def test_delete_and_confirm_are_serialized(self):
        client = self._app_client()
        task, path = self._create(client, _PROMPT)
        review = _goal_review(client.get(path + "/goal").json(), task)
        barrier = Barrier(2)

        def send(method, url, **kwargs):
            barrier.wait(timeout=5)
            return client.request(method, url, **kwargs).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            deletion = pool.submit(send, "DELETE", path)
            confirm = pool.submit(send, "POST", path + "/goal/confirm", json=review)
            self.assertIn((deletion.result(), confirm.result()), {(204, 404), (409, 200)})

        _, draft = self._create(client)
        response = client.post(draft + "/attachments", files={"file": ("draft.txt", b"draft")})
        ref = response.json()["attachments"][0]
        self.assertEqual(client.delete(draft).status_code, 204)
        for suffix in ("", "/messages", "/goal", "/events", "/artifacts/" + ref["artifact_id"]):
            self.assertEqual(client.get(draft + suffix).status_code, 404)

    def test_confirmed_issue_is_frozen_as_research_evidence_only(self):
        from reproagent.worker.runtime import confirmed_materials

        url = "https://github.com/example/project/issues/7"
        importer = PublicDiscussionImporter(lambda _: json.dumps({"body": _PROMPT + "\nhttps://example.org/data.csv"}))
        client = self._app_client(importer=importer)
        task, path = self._create(client)
        reply = client.post(path + "/imports", json={"url": url})
        self.assertEqual(reply.status_code, 201, reply.text)
        settled(client, path)
        review = _goal_review(client.get(path + "/goal").json(), client.get(path).json())
        self.assertEqual(client.post(path + "/goal/confirm", json=review).status_code, 200)
        files, imports, urls = confirmed_materials(self.database, TaskRepository(self.database), task["id"])
        self.assertFalse(files)
        self.assertEqual([m.source.url for m in imports], [url])
        self.assertFalse(urls)
        self.assertIn("https://example.org/data.csv", imports[0].text)

    def test_public_imports_keep_body_and_origin(self):
        fixtures = {
            "https://api.github.com/repos/pandas-dev/pandas/issues/123":
                {"body": "Issue body", "title": "Test Issue", "user": {"login": "reporter"}},
            "https://api.github.com/repos/pandas-dev/pandas/issues/comments/456":
                {"body": "Comment body", "issue_url": "https://api.github.com/repos/pandas-dev/pandas/issues/123"},
            "https://api.stackexchange.com/2.3/questions/123?site=stackoverflow&filter=withbody":
                {"items": [{"question_id": 123, "title": "A &amp; B", "body": "<p>Question body</p>"}]},
            "https://api.stackexchange.com/2.3/answers/456?site=stackoverflow&filter=withbody":
                {"items": [{"question_id": 123, "answer_id": 456, "body": "<p>Answer body</p>"}]},
        }

        def fetch(url):
            if url not in fixtures:
                raise RunnerError("Public source unavailable")
            return json.dumps(fixtures[url])

        client = self._app_client(importer=PublicDiscussionImporter(fetch))
        _, path = self._create(client)
        for url, kind, body in (
            ("https://github.com/pandas-dev/pandas/issues/123", "issue", "Issue body"),
            ("https://github.com/pandas-dev/pandas/issues/123#issuecomment-456", "comment", "Comment body"),
            ("https://stackoverflow.com/questions/123/example", "question", "<p>Question body</p>"),
            ("https://stackoverflow.com/questions/123/example/456#456", "answer", "<p>Answer body</p>"),
                        ("https://stackoverflow.com/a/456", "answer", "<p>Answer body</p>"),
            ("https://stackoverflow.com/q/123", "question", "<p>Question body</p>"),
        ):
            with self.subTest(url=url):
                response = client.post(path + "/imports", json={"url": url})
                self.assertEqual(response.status_code, 201, response.text)
                message = response.json()
                self.assertEqual(message["text"], body)
                self.assertEqual(message["source"]["kind"], kind)
                self.assertEqual(message["source"]["url"], url)
                self.assertIn(message, client.get(path + "/messages").json())

        before = client.get(path + "/messages").json()
        failed = client.post(path + "/imports", json={"url": "https://stackoverflow.com/a/999"})
        self.assertEqual(failed.json()["detail"]["code"], "import_failed")
        mismatch = client.post(path + "/imports", json={"url": "https://stackoverflow.com/questions/789/test/456"})
        self.assertEqual(mismatch.json()["detail"]["code"], "unsupported_url")
        self.assertEqual(client.get(path + "/messages").json(), before)

    def test_history_uses_task_scoped_cursors_with_sequence_gaps(self):
        client = self._app_client()
        _, path = self._create(client)
        _, other = self._create(client)
        client.post(path + "/messages", json={"text": _PROMPT})
        first = client.get(path + "/events", params={"limit": 1}).json()
        second = client.get(path + "/events", params={"cursor": first["next_cursor"]}).json()
        self.assertGreater(second["items"][0]["seq"], first["items"][0]["seq"] + 1)
        self.assertIsNone(second["next_cursor"])
        self.assertEqual(client.get(other + "/events", params={"cursor": first["next_cursor"]}).status_code, 400)
        self.assertEqual(client.get(
            other + "/events/stream", headers={"Last-Event-ID": first["next_cursor"]},
        ).status_code, 400)
        self.assertEqual(client.get(path + "/events/stream", params={"after_seq": 2**63}).status_code, 422)

    def test_http_stream_delivers_live_worker_events_and_resumes(self):
        with patch("reproagent.api.tasks._HEARTBEAT_SECONDS", 0.05):
            client = self._live_client()
            task, path = self._create(client, _PROMPT)
            events = client.get(path + "/events").json()["items"]
            tail = events[-1]["seq"]
            with client.stream("GET", path + "/events/stream", params={"after_seq": tail}) as stream:
                lines = stream.iter_lines()
                self.assertEqual(next(lines), ": connected")
                self.assertEqual(next(line for line in lines if line), ": heartbeat")
                review = _goal_review(client.get(path + "/goal").json(), task)
                self.assertEqual(client.post(path + "/goal/confirm", json=review).status_code, 200)
                running = _next_event(lines)
                self.assertEqual(running["payload"]["status"], "RESEARCHING")
                _run_worker(self.database)
                staged = _next_event(lines)
                self.assertEqual(staged["type"], "plan.updated")

            while_offline = client.get(path + "/events", params={"cursor": staged["event_id"]}).json()["items"]
            self.assertEqual(while_offline[-1]["payload"]["waiting_reason"], "confirm_package")
            with client.stream(
                "GET", path + "/events/stream", params={"after_seq": 2**63 - 1},
                headers={"Last-Event-ID": staged["event_id"]},
            ) as restarted:
                self.assertEqual(_next_event(restarted.iter_lines()), while_offline[0])

            plan = client.get(path + "/plan").json()
            review = {
                "reviewed": plan["reference"], "expected_revision": client.get(path).json()["revision"],
                "selected_candidate_ids": [plan["candidates"][0]["candidate_id"]],
            }
            self.assertEqual(client.post(path + "/plan/confirm", json=review).status_code, 200)
            _run_worker(self.database)
            events = client.get(path + "/events").json()["items"]
            self.assertEqual(
                [event["payload"]["stage"] for event in events if event["type"] == "execution.stage_changed"],
                ["environment_setup", "baseline_reproduction", "solution_execution", "independent_verification"],
            )
            self.assertEqual(events[-2]["type"], "report.ready")
            activities = [e["payload"]["activity"] for e in events if e["type"] == "log" and e["payload"].get("activity")]
            self.assertEqual(activities[-1]["kind"], "report")
            candidate = [a for a in activities if a.get("candidate_id")]
            self.assertEqual({a["candidate_index"] for a in candidate if a["kind"] == "stage"}, {1})
            self.assertEqual({a["group_id"] for a in candidate}, {candidate[0]["attempt_id"]})
            self.assertEqual(candidate[-1]["verdict"], "INCONCLUSIVE")
            self.assertEqual(candidate[-1]["status"], "skipped")
            with client.stream("GET", path + "/events/stream", params={"after_seq": events[-4]["seq"]}) as replay:
                self.assertEqual(_next_event(replay.iter_lines()), events[-3])

    @patch("reproagent.api.tasks._HEARTBEAT_SECONDS", 0.05)
    def test_long_research_and_execution_resume_without_lost_or_repeated_events(self):
        client = self._live_client()
        task, path = self._create(client, _PROMPT)
        history_url = path + "/events"
        stream_url = history_url + "/stream"
        observed = client.get(history_url).json()["items"]
        start_seq = observed[-1]["seq"]

        with client.stream("GET", stream_url, params={"after_seq": start_seq},
                           headers={"Connection": "close"}) as stream:
            self.assertEqual(stream.status_code, 200)
            review = _goal_review(client.get(path + "/goal").json(), task)
            self.assertEqual(client.post(path + "/goal/confirm", json=review).status_code, 200)
            running = _next_event(stream.iter_lines())
            self.assertEqual(running["payload"]["status"], "RESEARCHING")
            observed.append(running)

        # The target connection is closed. Another task consumes global sequence numbers.
        self._create(client, _PROMPT)
        research = stub_worker(self.database)
        original_research = research.workflow.research.research
        research_count = 125
        audits = [("update_plan", "completed"), ("update_goal_facts", "denied"), ("set_direction", "failed")]

        async def research_with_sources(context, goal):
            for _ in range(research_count):
                await context.emit_event(RunnerEvent(type="research_source", message="offline fixture source"))
            for tool, outcome in audits:
                await context.emit_event(RunnerEvent(type="tool_audit", message=f"research {tool} {outcome}"))
            return await original_research(context, goal)

        research.workflow.research.research = research_with_sources
        self.assertTrue(asyncio.run(research.run_once()))
        pending = len(self._stored_event_keys(task["id"])) - len(observed)
        replayed = self._resume_sse(client, stream_url, observed[-1]["event_id"], pending, after_seq=start_seq)
        progress = [item["payload"] for item in replayed if item["type"] == "research.progress"]
        self.assertEqual(len(progress), research_count + len(audits))
        self.assertEqual([(p["tool"], p["outcome"]) for p in progress if p["kind"] == "tool"], audits)
        self.assertEqual(replayed[-1]["payload"]["waiting_reason"], "confirm_package")
        observed.extend(replayed)

        plan = client.get(path + "/plan").json()
        review = {"reviewed": plan["reference"], "expected_revision": client.get(path).json()["revision"],
                  "selected_candidate_ids": [plan["candidates"][0]["candidate_id"]]}
        with client.stream("GET", stream_url, headers={
            "Last-Event-ID": observed[-1]["event_id"], "Connection": "close",
        }) as stream:
            self.assertEqual(stream.status_code, 200)
            confirmation = client.post(path + "/plan/confirm", json=review)
            self.assertEqual(confirmation.status_code, 200, confirmation.text)
            run_id = confirmation.json()["task"]["latest_run_id"]
            executing = _next_event(stream.iter_lines())
            self.assertEqual(executing["payload"]["status"], "EXECUTING")
            observed.append(executing)

        self._create(client)
        execution = stub_worker(self.database)
        original_attempt = execution.workflow.execution.run_attempt
        log_entries = [f"offline fixture execution log {index}" for index in range(143)]

        async def execute_with_logs(context, package, attempt):
            for entry in log_entries:
                await context.emit_event(RunnerEvent(type="log", message=entry))
            return await original_attempt(context, package, attempt)

        execution.workflow.execution.run_attempt = execute_with_logs
        self.assertTrue(asyncio.run(execution.run_once()))
        backfill, pages = self._page_events(client, history_url, cursor=observed[-1]["event_id"])
        self.assertGreater(pages, 1)
        logs = [item for item in backfill if item["type"] == "log" and item["payload"]["message"] in log_entries]
        self.assertEqual([item["payload"]["message"] for item in logs], log_entries)
        self.assertTrue(all(item["run_id"] == run_id for item in logs))
        observed.extend(backfill)

        posted = client.post(path + "/messages", json={"text": "验收记录：已阅读本次报告。"})
        self.assertEqual(posted.status_code, 201, posted.text)
        late, = self._resume_sse(client, stream_url, observed[-1]["event_id"], 1)
        self.assertEqual((late["type"], late["payload"]["message_id"]), ("message.added", posted.json()["message_id"]))
        observed.append(late)
        self.assertEqual(client.get(history_url, params={"cursor": late["event_id"]}).json(),
                         {"items": [], "next_cursor": None})

        reference, _ = self._page_events(client, history_url)
        self.assertEqual(observed, reference)
        self.assertEqual([(item["seq"], item["event_id"], item["type"], item["run_id"]) for item in observed],
                         self._stored_event_keys(task["id"]))
        self.assertTrue(all(item["task_id"] == task["id"] for item in observed))
        self.assertEqual(len({item["event_id"] for item in observed}), len(observed))
        self.assertTrue(any(b["seq"] > a["seq"] + 1 for a, b in zip(observed, observed[1:])))
        report, = [item for item in observed if item["type"] == "report.ready"]
        self.assertEqual(report["run_id"], run_id)
        print(f"HTTP reconnect: {len(observed)} unique events in SQLite order, "
              f"{len(replayed)} recovered by research SSE, {len(backfill)} in {pages} execution pages, "
              "1 event after REST catch-up.", flush=True)

    def _stored_event_keys(self, task_id):
        with closing(connect(self.database)) as db:
            return db.execute("SELECT seq,event_id,type,run_id FROM events WHERE task_id=? ORDER BY seq",
                              (task_id,)).fetchall()

    def _resume_sse(self, client, url, event_id, count, *, after_seq=None):
        params = {"after_seq": after_seq} if after_seq is not None else {}
        with client.stream("GET", url, params=params,
                           headers={"Last-Event-ID": event_id, "Connection": "close"}) as stream:
            self.assertEqual(stream.status_code, 200)
            lines = stream.iter_lines()
            self.assertEqual(next(lines), ": connected")
            replayed = [_next_event(lines) for _ in range(count)]
            self.assertEqual(next(line for line in lines if line), ": heartbeat")
            return replayed

    def _page_events(self, client, url, *, cursor=None):
        events = []
        for page_number in range(1, 25):
            params = {"limit": 17}
            if cursor is not None:
                params["cursor"] = cursor
            response = client.get(url, params=params)
            self.assertEqual(response.status_code, 200, response.text)
            page = response.json()
            events.extend(page["items"])
            next_cursor = page["next_cursor"]
            if next_cursor is None:
                return events, page_number
            self.assertEqual(next_cursor, page["items"][-1]["event_id"])
            self.assertNotEqual(cursor, next_cursor)
            cursor = next_cursor
        self.fail("Event pagination did not reach the history tail.")

    def test_research_audit_history_and_stream_survive_legacy_records(self):
        client = self._live_client()
        task, path = self._create(client, _PROMPT)
        review = _goal_review(client.get(path + "/goal").json(), task)
        self.assertEqual(client.post(path + "/goal/confirm", json=review).status_code, 200)
        tail = client.get(path + "/events").json()["items"][-1]
        events = EventRepository(self.database)
        events.append(
            event_id="old-audit", task_id=task["id"], timestamp=1, type="log",
            payload={"channel": "system", "message": "research search_public completed"},
        )
        store = LocalArtifactStore(self.database)
        source = AsyncMock()
        source.search.return_value = [
            {"url": "https://example.org/source", "excerpt": "synthetic-private https://example.org/a https://example.org/b"},
            {"warning": "synthetic-private"},
        ]
        source.fetch.side_effect = lambda url, **page: {"url": url, "excerpt": "synthetic-private"}
        model = AsyncMock()
        model.run.return_value = AgentTurn(json.dumps({
            "candidates": [{"candidate_id": "csv", "title": "Specify dtype", "steps": ["Preserve Int64"],
                            "evidence_ids": ["source-1"]}],
            "environment_spec": {"base_image": "python:3.12-slim", "cpu_millicores": 1000,
                                 "memory_bytes": 134217728},
            "reproduction_steps": ["Inspect the input."], "proposed_scope": {},
            "oracle": {"path": "oracle.py", "script": "assert True",
                       "failure_assertions": ["Baseline dtype"], "acceptance_assertions": ["Int64 dtype"]},
        }))
        model.run.side_effect = [AgentTurn('{"query":"nullable types"}'), model.run.return_value]
        agent = ResearchAgent(model, source, store)

        class ResearchWithDeniedCall:
            async def research(inner_self, context, goal):
                server = create_research_server(
                    source, store, readable_artifacts=frozenset(),
                    gateway=ToolGateway(context, PolicyGuard("research")),
                )
                async with Client(server) as tools:
                    with self.assertRaises(ToolError):
                        await tools.call_tool("fetch_public", {"url": "https://127.0.0.1/not-allowed"})
                return await agent.research(context, goal)

        workflow = Workflow(
            research=ResearchWithDeniedCall(), execution=None, sandbox=None, verification=None,
            reports=None, packager=None,
        )
        worker = Worker(JobRepository(self.database), TaskRepository(self.database), events, workflow)
        self.assertTrue(asyncio.run(worker.run_once()))
        response = client.get(path + "/events", params={"cursor": tail["event_id"]})
        self.assertEqual(response.status_code, 200, response.text)
        history = response.json()["items"]
        progress = history[:-2]
        self.assertEqual([event["type"] for event in history],
                         ["research.progress"] * 9 + ["plan.updated", "task.status_changed"])
        self.assertEqual(progress[0]["event_id"], "old-audit")
        self.assertIsNone(progress[0]["payload"]["job_id"])
        self.assertTrue(all(event["run_id"] is None for event in progress))
        self.assertTrue(all(event["payload"]["job_id"] for event in progress[1:]))
        self.assertEqual([(event["payload"]["tool"], event["payload"]["outcome"]) for event in progress[:5]], [
            ("search_public", "completed"), ("fetch_public", "denied"),
            ("search_public", "completed"), ("fetch_public", "completed"), ("fetch_public", "completed"),
        ])
        self.assertEqual([event["payload"]["kind"] for event in progress[5:]],
                         ["degraded", "source", "source", "source"])
        self.assertNotIn("synthetic-private", response.text)
        self.assertEqual(history[-1]["payload"]["waiting_reason"], "confirm_package")
        with client.stream("GET", path + "/events/stream", params={"after_seq": tail["seq"]}) as stream:
            lines = stream.iter_lines()
            self.assertEqual([_next_event(lines) for _ in history[:2]], history[:2])
        with client.stream("GET", path + "/events/stream", headers={"Last-Event-ID": history[1]["event_id"]}) as stream:
            lines = stream.iter_lines()
            self.assertEqual([_next_event(lines) for _ in history[2:]], history[2:])

    def test_inputs_return_while_model_waits_and_only_saved_inputs_interrupt(self):
        started = []
        cancelled = []

        async def blocked(context, messages, *, goal):
            started.append(messages)
            await context.emit_event(RunnerEvent(type="text", message="半段回复"))
            try:
                await asyncio.Future()
            finally:
                cancelled.append(context.run_id)

        importer = PublicDiscussionImporter(lambda _: json.dumps({"body": "new evidence"}))
        client = self._live_client(clarify=blocked, importer=importer)
        header = {"X-Submission-ID": "23638b763ac44bceba96085f57f213de"}
        created = client.post("/api/tasks", json={"prompt": "A"}, headers=header).json()
        self.assertEqual(created["id"], header["X-Submission-ID"])
        self.assertEqual(client.post("/api/tasks", json={"prompt": "A"}, headers=header).status_code, 409)
        path = "/api/tasks/" + created["id"]
        first = created["initial_message"]["message_id"]
        self.assertEqual(first, created["clarification_id"])
        self.assertEqual(client.get(path + "/messages").json(), [created["initial_message"]])
        self.assertEqual(client.post(path + "/imports", json={"url": "https://invalid.test"}).status_code, 400)
        self.assertEqual(client.post(path + "/attachments", files={"file": ("verification.json", b"x")}).status_code, 400)
        self.assertEqual(client.get(path).json()["clarification_id"], first)
        with patch("starlette.requests.Request.is_disconnected", AsyncMock(return_value=True)):
            response = client.post(path + "/imports", json={"url": "https://github.com/pandas-dev/pandas/issues/1"})
            self.assertEqual(response.status_code, 409)
        self.assertEqual(cancelled, [])
        second = client.post(path + "/messages", json={"text": "B"})
        self.assertEqual(second.status_code, 201)
        self.assertEqual(client.post(f"{path}/clarifications/{first}/stop").json(), {"status": "stopped"})
        self.assertEqual(client.get(path).json()["clarification_id"], second.json()["message_id"])
        duplicate = client.post(path + "/messages", json={"text": "B"},
                                headers={"X-Submission-ID": second.json()["message_id"]})
        self.assertEqual(duplicate.status_code, 409)
        self.assertEqual([m.text for m in started[1]], ["A", "B"])
        stale = client.post(path + "/attachments", headers={"X-Previous-Input": first},
                            files={"file": ("stale.txt", b"late")})
        self.assertEqual(stale.status_code, 409)
        third = client.post(path + "/attachments", files={"file": ("log.txt", b"ok")})
        self.assertEqual(third.status_code, 201, third.text)
        fourth = client.post(path + "/imports", json={"url": "https://github.com/pandas-dev/pandas/issues/1"})
        self.assertEqual(fourth.status_code, 201, fourth.text)
        last = fourth.json()["message_id"]
        for _ in range(2):
            self.assertEqual(client.post(f"{path}/clarifications/{last}/stop").json()["status"], "stopped")
        self.assertIsNone(client.get(path).json()["clarification_id"])
        rows = client.get(path + "/messages").json()
        self.assertEqual([m["text"] for m in rows[::2]], ["A", "B", "log.txt", "new evidence"])
        self.assertEqual([m["generation_status"] for m in rows[1::2]], ["stopped"] * 4)
        self.assertEqual(cancelled, [m["message_id"] for m in rows[::2]])
        self.assertEqual(client.get(path + "/goal").status_code, 404)

    def test_live_snapshot_deltas_reconnect_and_review_guard(self):
        advance = Event()
        async def clarify(context, messages, *, goal):
            await context.emit_event(RunnerEvent(type="reasoning", message="公开进度"))
            context.on_delta("text", "半")
            if await asyncio.to_thread(advance.wait, 5):
                context.on_delta("text", "句")
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                context.on_delta("text", "迟到")
                return ClarificationResult(questions=("late",))

        def frame(lines):
            for line in lines:
                if line == "event: clarification":
                    return json.loads(next(lines).removeprefix("data: "))
            self.fail("Missing named SSE frame")

        client = self._live_client(clarify=clarify)
        _, path = self._create(client)
        goal = client.patch(path + "/goal", json={"expected_revision": 0, "observed_behavior": "error",
                            "expected_behavior": "ok", "goal": "Check"}).json()
        turn = client.post(path + "/messages", json={"text": "补充"}).json()["message_id"]
        review = _goal_review(goal, client.get(path).json())
        self.assertEqual(client.post(path + "/goal/confirm", json=review).status_code, 409)
        self.assertEqual(client.post(path + "/messages", json={
            "text": "确认目标", "reviewed_goal": review}).status_code, 409)
        self.assertEqual(client.post(path + "/messages", json={"text": "确认目标"}).status_code, 409)
        self.assertEqual(client.get(path).json()["clarification_id"], turn)
        endpoint = path + "/events/stream?clarifications=true"
        with client.stream("GET", endpoint) as stream:
            lines = stream.iter_lines()
            snapshot = frame(lines)
            self.assertEqual((snapshot["text"], snapshot["reasoning"]), ("半", "公开进度"))
            advance.set()
            delta = frame(lines)
            self.assertEqual((delta["value"], delta["seq"]), ("句", snapshot["seq"] + 1))
        with client.stream("GET", endpoint) as stream:
            lines = stream.iter_lines()
            self.assertEqual(frame(lines)["text"], "半句")
            client.post(f"{path}/clarifications/{turn}/stop").raise_for_status()
            end = frame(lines)
            self.assertEqual(end["reply"]["generation_status"], "stopped")
        self.assertEqual(client.get(path + "/goal").json(), goal)
        self.assertEqual(client.get(path + "/messages").json()[-1]["text"], "半句")
        self.assertNotIn("公开进度", client.get(path + "/events").text)

    def test_retry_reuses_failed_attachment_once_with_independent_cancellation(self):
        seen = []
        async def clarify(context, messages, *, goal):
            seen.append((context.run_id, messages))
            if len(seen) == 1:
                raise RunnerError("synthetic private details")
            if len(seen) == 2:
                await asyncio.Future()
            return ClarificationResult(questions=("已恢复",))

        client = self._app_client(clarify=clarify)
        _, path = self._create(client)
        _, other = self._create(client)
        original = client.post(path + "/attachments", files={"file": ("input.txt", b"ok")}).json()
        settled(client, path)
        failed = client.get(path + "/messages").json()[-1]
        self.assertEqual(failed["generation_status"], "failed")
        suffix = "/messages/" + failed["message_id"] + "/retry"
        self.assertEqual(client.post(other + suffix).status_code, 404)
        first = client.post(path + suffix)
        self.assertEqual(first.status_code, 202, first.text)
        retry = first.json()["clarification_id"]
        self.assertNotEqual(retry, original["message_id"])
        self.assertEqual(client.post(path + suffix).status_code, 409)
        old = client.post(path + "/clarifications/" + original["message_id"] + "/stop")
        self.assertEqual(old.json()["status"], "failed")
        self.assertEqual(client.get(path).json()["clarification_id"], retry)
        self.assertEqual(client.post(f"{path}/clarifications/{retry}/stop").json()["status"], "stopped")
        self.assertEqual(client.post(path + suffix).status_code, 202)
        settled(client, path)
        self.assertEqual(client.post(path + suffix).status_code, 409)
        rows = client.get(path + "/messages").json()
        self.assertEqual([m for m in rows if m["role"] == "user"], [original])
        self.assertEqual(rows[-1]["retry_of"], failed["message_id"])
        self.assertEqual(rows[-1]["text"], "已恢复")
        self.assertEqual(len(seen), 3)
        self.assertEqual(seen[0][1], seen[2][1])
        self.assertTrue(seen[2][1][-1].attachments)
        self.assertEqual(client.post(path + "/messages/" + rows[-1]["message_id"] + "/retry").status_code, 409)

    def test_restart_marks_interrupted_turn_without_reissuing_it(self):
        called = []
        async def wait(context, messages, *, goal):
            called.append(context.run_id)
            await asyncio.Future()

        with TestClient(create_app(self.database, clarify=wait)) as first:
            task = first.post("/api/tasks", json={"prompt": "hello"}).json()
        with TestClient(create_app(self.database, clarify=wait)) as second:
            path = "/api/tasks/" + task["id"]
            self.assertIsNone(second.get(path).json()["clarification_id"])
            self.assertEqual(second.get(path + "/messages").json()[-1]["generation_status"], "failed")
            self.assertEqual(called, [task["clarification_id"]])

    def _live_client(self, **options):
        sock = self.enterContext(socket.socket())
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(
            create_app(self.database, **options), log_level="error", timeout_graceful_shutdown=2,
        ))
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()

        def stop():
            server.should_exit = True
            thread.join(timeout=5)
            self.assertFalse(thread.is_alive())

        self.addCleanup(stop)
        deadline = monotonic() + 5
        while thread.is_alive() and not server.started and monotonic() < deadline:
            sleep(0.02)
        self.assertTrue(server.started, "Uvicorn did not start")
        return self.enterContext(httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=5))


def _next_event(lines):
    deadline = monotonic() + 5
    for line in lines:
        if line.startswith("id: "):
            event_id = line[4:]
            data = next(lines)
            if not data.startswith("data: ") or next(lines) != "":
                raise AssertionError("Expected a complete SSE event frame")
            event = json.loads(data[6:])
            if event["event_id"] != event_id:
                raise AssertionError("SSE id differs from event_id")
            return event
        if monotonic() >= deadline:
            break
    raise AssertionError("No SSE event arrived before the deadline")
