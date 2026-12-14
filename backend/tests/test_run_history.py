import asyncio
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from fastapi.testclient import TestClient

from reproagent.api.main import create_app
from reproagent.application.verification.report import chunks
from reproagent.infrastructure.storage import LocalArtifactStore
from reproagent.infrastructure.storage.database import connect


class RunHistoryTests(TestCase):
    def setUp(self):
        self.database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        self.client = self.enterContext(TestClient(create_app(self.database)))
        self.task = self.client.post("/api/tasks", json={}).json()["id"]
        self.path = f"/api/tasks/{self.task}"
        self.store = LocalArtifactStore(self.database)

    def insert(self, run, status, payload):
        with closing(connect(self.database)) as db:
            db.execute("""
                INSERT INTO runs(run_id, task_id, kind, status, result_json, created_at, updated_at)
                VALUES (?, ?, 'execute', ?, ?, 1000, 2000)
            """, (run, self.task, status, json.dumps(payload)))

    def test_tied_timestamps_legacy_rows_and_expired_files_preserve_latest_progress(self):
        self.assertEqual(self.client.get(self.path + "/runs").json(), [])
        self.assertEqual(self.client.get("/api/tasks/missing/runs").status_code, 404)
        self.assertEqual(self.client.get(self.path + "/runs/missing").status_code, 404)
        for name in ("earlier", "another"):
            ref = asyncio.run(self.store.publish(chunks(name.encode()), media_type="text/plain"))
            self.insert(name, "FINISHED", {"report": ref.model_dump()})
        self.insert("active", "RUNNING", {"report": ref.model_dump()})
        before = self.client.get(self.path).json()
        runs = self.client.get(self.path + "/runs").json()
        self.assertEqual([row["run_id"] for row in runs], ["active", "another", "earlier"])
        self.assertIsNone(runs[0]["report"])
        self.assertIsNone(runs[1]["goal_version"])
        self.assertTrue(runs[1]["report"]["available"])
        old = self.client.get(self.path + "/runs/earlier").json()
        self.assertEqual(old["report"], runs[2]["report"])
        self.assertNotEqual(old["report"]["sha256"], runs[1]["report"]["sha256"])
        self.assertEqual(self.client.get(self.path + "/progress").json()["run_id"], "active")
        self.assertEqual(self.client.get(self.path).json(), before)
        (self.database.parent / "artifacts" / ref.artifact_id).write_bytes(b"x")
        damaged = self.client.get(self.path + "/runs/another").json()["report"]
        self.assertFalse(damaged["available"])
        self.assertEqual(damaged["unavailable_reason"], "mismatch")
        self.assertEqual(damaged["sha256"], ref.sha256)

    def test_foreign_manifest_and_unrelated_attempts_are_never_published(self):
        self.insert("one", "FINISHED", {"manifest": {"task_id": self.task, "run_id": "two"}})
        self.assertEqual(self.client.get(self.path + "/runs/one").status_code, 404)
        self.insert("two", "FINISHED", {
            "attempts": [{"run_id": "other", "attempt_id": "foreign", "candidate_id": "foreign"}],
        })
        detail = self.client.get(self.path + "/runs/two")
        self.assertEqual(detail.status_code, 200)
        self.assertNotIn("foreign", detail.text)
        self.assertEqual(detail.json()["attempts"], [])
