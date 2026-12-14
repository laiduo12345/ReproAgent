import asyncio
import json
import unittest
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from reproagent.api.main import create_app
from reproagent.application.agents.execution import ExecutionAgent
from reproagent.application.verification.report import ReportBuilder, chunks
from reproagent.domain.models import CandidateSolution, ExecutionScope
from reproagent.domain.ports import CommandOutput
from reproagent.infrastructure.agent.adapters import AgentTurn
from reproagent.infrastructure.storage import EventRepository, LocalArtifactStore
from reproagent.infrastructure.storage.jobs import JobRepository
from reproagent.infrastructure.storage.task_repository import TaskRepository
from reproagent.worker.service import Worker
from reproagent.worker.stubs import FakeAgentRunner, FakeReportPublisher, FakeSandbox, FakeVerifier
from reproagent.worker.workflow import Workflow


class AttemptArtifactsTests(unittest.TestCase):
    def test_downloads_every_attempt_artifact_by_published_report_reference(self):
        database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        client = self.enterContext(TestClient(create_app(database)))
        store = LocalArtifactStore(database)
        patches = tuple(
            f"diff --git a/reproduce.py b/reproduce.py\n--- a/reproduce.py\n+++ b/reproduce.py\n"
            f"@@ -1 +1 @@\n-value = 0\n+value = {value}\n".encode()
            for value in (1, 2)
        )

        class Sandbox(FakeSandbox):
            async def apply_patch(self, sandbox_id, patch):
                await self.write_file(sandbox_id, "fixture.diff", patch)

            async def export_diff(self, sandbox_id):
                return await self.read_file(sandbox_id, "fixture.diff", start=0, stop=4096)

            async def exec_cmd(self, sandbox_id, argv, *, timeout_ms, cwd=".", on_output=None):
                if on_output:
                    fixture_log = await self.export_diff(sandbox_id) * 200
                    await on_output(CommandOutput(stream="stdout", data=fixture_log))
                return await super().exec_cmd(sandbox_id, argv, timeout_ms=timeout_ms, cwd=cwd)

        class Research(FakeAgentRunner):
            async def research(self, context, goal):
                draft = await super().research(context, goal)
                return replace(
                    draft,
                    candidates=tuple(CandidateSolution(candidate_id=f"candidate-{index}",
                        title=f"Fixture {index}", steps=("Set a value.",), derivation="Offline fixture.")
                        for index in (1, 2)),
                    proposed_scope=ExecutionScope(writable_paths=("reproduce.py",)),
                )

        class Verifier(FakeVerifier):
            async def verify_attempt(self, context, package, baseline, attempt):
                result = await super().verify_attempt(context, package, baseline, attempt)
                evidence = await store.publish(chunks(attempt.candidate_id.encode()), media_type="text/plain")
                return result.model_copy(update={"fix_verification": result.fix_verification.model_copy(
                    update={"artifacts": (evidence,)},
                )})

        sandbox = Sandbox()
        model = AsyncMock()
        model.run.side_effect = [AgentTurn(json.dumps({"patch": patch.decode()})) for patch in patches]
        worker = Worker(JobRepository(database), TaskRepository(database), EventRepository(database), Workflow(
            research=Research(store, sandbox),
            execution=ExecutionAgent(model, sandbox, store, checks=(("python", "reproduce.py"),)),
            sandbox=sandbox, verification=Verifier(sandbox), reports=ReportBuilder(store),
            packager=FakeReportPublisher(store),
        ))
        task = client.post("/api/tasks", json={"prompt": "目标：保留整数\n实际：浮点\n预期：整数"}).json()
        other = client.post("/api/tasks", json={}).json()
        path = f"/api/tasks/{task['id']}"
        goal = client.get(path + "/goal").json()
        confirm = client.post(path + "/goal/confirm", json={
            "reviewed": {"object_id": goal["goal_id"], "version": goal["version"], "content_hash": goal["content_hash"]},
            "expected_revision": task["revision"],
        })
        self.assertEqual(confirm.status_code, 200, confirm.text)
        self.assertTrue(asyncio.run(worker.run_once()))
        draft = client.get(path + "/plan").json()
        confirm = client.post(path + "/plan/confirm", json={
            "reviewed": draft["reference"], "expected_revision": client.get(path).json()["revision"],
            "selected_candidate_ids": ["candidate-1", "candidate-2"],
        })
        self.assertEqual(confirm.status_code, 200, confirm.text)
        run_id = confirm.json()["task"]["latest_run_id"]
        report_path = f"{path}/runs/{run_id}/report"
        self.assertEqual(client.get(report_path).status_code, 404)
        run_path = f"{path}/runs/{run_id}"
        queued = client.get(run_path).json()
        self.assertEqual(queued["status"], "QUEUED")
        self.assertEqual(queued["package_version"], confirm.json()["task"]["package_version"])
        self.assertEqual(queued["confirmation_id"], confirm.json()["confirmation"]["confirmation_id"])
        self.assertIsNone(queued["report"])
        self.assertTrue(asyncio.run(worker.run_once()))
        summary = client.get(report_path)
        self.assertEqual(summary.status_code, 200, summary.text)
        report = client.get(path + "/artifacts/" + summary.json()["report"]["artifact_id"]).json()
        self.assertEqual(len(report["attempts"]), 2)
        detail = client.get(run_path).json()
        self.assertEqual(detail["selected_candidate_ids"], ["candidate-1", "candidate-2"])
        self.assertEqual([c["candidate_id"] for c in detail["candidates"]], detail["selected_candidate_ids"])
        self.assertEqual(detail["verification"], summary.json()["verification"])
        self.assertTrue(detail["reproduction_package"]["available"])
        self.assertEqual(len(detail["attempts"]), 2)
        self.assertEqual(client.get(f"/api/tasks/{other['id']}/runs/{run_id}").status_code, 404)
        by_id = {row["attempt"]["attempt_id"]: row for row in detail["attempts"]}
        for attempt, verification, patch in zip(report["attempts"], report["verifications"], patches, strict=True):
            archived = by_id[attempt["attempt_id"]]
            self.assertEqual(archived["attempt"]["patch"], attempt["patch"])
            self.assertEqual(archived["verification"]["verification_id"], verification["verification_id"])
            self.assertNotIn(attempt["patch"], summary.json()["artifacts"])
            for ref, body in (
                (attempt["patch"], patch), (attempt["artifacts"][0], patch * 200),
                (verification["fix_verification"]["artifacts"][0], attempt["candidate_id"].encode()),
            ):
                download = client.get(path + "/artifacts/" + ref["artifact_id"])
                self.assertEqual(download.status_code, 200, download.text)
                self.assertEqual(download.content, body)
                self.assertEqual(len(download.content), ref["size_bytes"])
                self.assertEqual(sha256(download.content).hexdigest(), ref["sha256"])
                denial = client.get(f"/api/tasks/{other['id']}/artifacts/{ref['artifact_id']}")
                self.assertEqual(denial.status_code, 404)
        unlinked = asyncio.run(store.publish(chunks(b"unlinked"), media_type="text/plain"))
        self.assertEqual(client.get(path + "/artifacts/" + unlinked.artifact_id).status_code, 404)

        # File retention may expire while the report and artifact index remain available.
        missing_id = report["attempts"][1]["patch"]["artifact_id"]
        (database.parent / "artifacts" / missing_id).unlink()
        self.assertEqual(asyncio.run(store.stat(missing_id)).artifact_id, missing_id)
        missing = client.get(f"{path}/artifacts/{missing_id}")
        self.assertEqual(missing.status_code, 404, missing.text)
        self.assertEqual(missing.json()["detail"]["code"], "not_found")
        self.assertEqual(client.get(report_path).status_code, 200)
        after = client.get(run_path).json()
        expired, = [a for a in after["artifacts"] if a["artifact_id"] == missing_id]
        self.assertFalse(expired["available"])
        self.assertEqual(expired["unavailable_reason"], "missing")
        self.assertEqual(expired["sha256"], report["attempts"][1]["patch"]["sha256"])
        self.assertEqual(after["verification"], detail["verification"])
