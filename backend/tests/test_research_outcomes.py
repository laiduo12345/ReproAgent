import asyncio
import json
import unittest
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock

from fastapi.testclient import TestClient

from reproagent.api.main import create_app
from reproagent.domain.models import GoalCardVersion, SourceEvidence
from reproagent.domain.ports import ResearchResult, RunnerError
from reproagent.infrastructure.storage import EventRepository, LocalArtifactStore, connect
from reproagent.infrastructure.storage.jobs import JobRepository
from reproagent.infrastructure.storage.task_repository import TaskRepository
from reproagent.worker.service import Worker
from reproagent.worker.stubs import FakeAgentRunner, FakeSandbox
from reproagent.worker.workflow import Workflow


class ResearchOutcomesTests(unittest.TestCase):
    def test_distinct_research_outcomes_preserve_inputs_and_gate_execution(self):
        database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        client = self.enterContext(TestClient(create_app(database)))
        tasks = TaskRepository(database)
        store = LocalArtifactStore(database)
        sandbox = FakeSandbox()
        stub = FakeAgentRunner(store, sandbox)
        source = SourceEvidence(
            evidence_id="source", source_url="https://example.org/reference",
            excerpt="Sample citation", retrieved_at=datetime.now(UTC),
        )
        empty = ResearchResult(evidence=(), candidates=(), no_solution=True)
        cases = [
            ("empty", empty, "not_found", "WAITING_USER", "research_followup", None),
            ("sources", replace(empty, evidence=(source,)), "not_found", "WAITING_USER", "research_followup", None),
            ("missing", ResearchResult(evidence=(), candidates=(), questions=("请补充样本。",)),
             "needs_input", "WAITING_USER", "research_followup", "additional_context"),
            ("degraded", None, "reviewable", "WAITING_USER", "confirm_package", None),
            ("model", RunnerError("private model response"), "failed", "FAILED", None, "technical_error"),
            ("budget", None, "budget_exhausted", "WAITING_USER", "budget_exhausted", "budget_authorization"),
        ]
        for case, result, status, task_status, reason, retry in cases:
            with self.subTest(case=case):
                research = AsyncMock()

                async def run(context, goal):
                    if case == "degraded":
                        draft = await stub.research(context, goal)
                        return replace(draft, evidence=(source,), warnings=("一处来源不可用。",))
                    if isinstance(result, Exception):
                        raise result
                    return result

                research.research.side_effect = run
                worker = Worker(JobRepository(database), tasks, EventRepository(database), Workflow(
                    research=research, execution=None, sandbox=sandbox, verification=None, reports=None, packager=None,
                ))
                task = client.post("/api/tasks", json={"prompt": "目标：转换 CSV\n实际：浮点\n预期：整数"}).json()
                path = f"/api/tasks/{task['id']}"
                self.assertIsNone(client.get(path + "/research-outcome").json())
                goal = GoalCardVersion.model_validate(client.get(path + "/goal").json())
                if case == "budget":
                    goal = GoalCardVersion.freeze(**{
                        **goal.model_dump(exclude={"content_hash"}),
                        "version": goal.version + 1, "budget": goal.budget.model_copy(update={"max_tokens": 0}),
                    })
                    task["revision"] = tasks.commit_transition(task["id"], task["revision"], goal,
                        at=datetime.now(UTC)).task.revision
                review = client.post(path + "/goal/confirm", json={
                    "reviewed": goal.reference().model_dump(), "expected_revision": task["revision"],
                })
                self.assertEqual(review.status_code, 200, review.text)
                if case == "model":
                    with self.assertLogs("reproagent.worker.service", level="ERROR"):
                        self.assertTrue(asyncio.run(worker.run_once()))
                else:
                    self.assertTrue(asyncio.run(worker.run_once()))
                if case == "budget":
                    research.research.assert_not_awaited()
                detail = client.get(path).json()
                self.assertEqual((detail["status"], detail["waiting_reason"], detail["research_status"]),
                                 (task_status, reason, status))
                self.assertEqual(detail["goal_version"], goal.reference().model_dump())
                self.assertTrue(client.get(path + "/messages").json())
                output = client.get(path + "/research-outcome").json()
                self.assertEqual((output["status"], output["retry_reason"]), (status, retry))
                self.assertEqual(bool(output["sources"]), case in {"sources", "degraded"})
                self.assertEqual(bool(output["questions"]), case == "missing")
                self.assertEqual(bool(output["warnings"]), case == "degraded")
                self.assertNotIn("private model response", json.dumps(output))
                events = client.get(path + "/events").json()["items"]
                self.assertEqual(events[-2]["type"], "plan.updated" if case == "degraded" else "research.outcome")
                if case != "degraded":
                    self.assertEqual(events[-2]["payload"], {"job_id": output["job_id"], "status": status})
                self.assertIsNone(events[-2]["run_id"])
                self.assertEqual(client.get(path + "/plan").status_code, 200 if case == "degraded" else 404)
                if case != "degraded":
                    self.assertEqual(client.post(path + "/plan/confirm", json={
                        "reviewed": goal.reference().model_dump(), "expected_revision": detail["revision"],
                        "selected_candidate_ids": ["fake"],
                    }).status_code, 409)
                with closing(connect(database)) as db:
                    jobs = db.execute("SELECT kind, status FROM jobs WHERE task_id = ?", (task["id"],)).fetchall()
                    self.assertEqual(jobs, [("research", "FAILED" if case == "model" else "SUCCEEDED")])
                    self.assertEqual(db.execute("SELECT COUNT(*) FROM runs WHERE task_id = ?", (task["id"],)).fetchone(), (0,))
