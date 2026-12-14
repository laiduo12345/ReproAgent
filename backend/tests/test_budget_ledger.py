import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import AsyncMock, patch
import os

from fastapi.testclient import TestClient

from reproagent.api.main import create_app
from reproagent.domain.models import BudgetUsage
from reproagent.domain.ports import BudgetExceeded
from reproagent.infrastructure.agent.adapters import AgentTurn
from reproagent.infrastructure.agent.metering import MeteredModel
from reproagent.infrastructure.agent.outbound import TaskModel
from reproagent.infrastructure.storage.budget_ledger import SQLiteBudgetLedger
from reproagent.infrastructure.storage.database import connect


class LedgerTests(TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "tasks.db"
        self.client = self.enterContext(TestClient(create_app(self.path)))
        self.task = self.client.post("/api/tasks", json={}).json()["id"]
        self.url = f"/api/tasks/{self.task}/budget"
        self.ledger = SQLiteBudgetLedger(self.path)

    def reserve(self, op, run=None, **kwargs):
        return asyncio.run(self.ledger.reserve(
            task_id=self.task, run_id=run, operation_id=op, estimate=BudgetUsage(**kwargs),
        ))

    def test_concurrent_admission_replay_immutable_settlement_and_restart(self):
        def submit(op):
            try:
                return self.reserve(op, tokens=15000)
            except BudgetExceeded:
                return None
        with ThreadPoolExecutor(max_workers=2) as pool:
            first, second = pool.map(submit, ["a", "b"])
        self.assertEqual(bool(first) + bool(second), 1)
        op, ticket = ("a", first) if first else ("b", second)
        self.assertEqual(self.reserve(op, tokens=15000), ticket)
        self.assertEqual(self.client.get(self.url).json()["reserved"]["tokens"], 15000)
        self.ledger = SQLiteBudgetLedger(self.path)
        for _ in range(2):
            asyncio.run(self.ledger.settle(ticket, BudgetUsage(tokens=112), estimate_basis="fixture"))
        with self.assertRaises(ValueError):
            asyncio.run(self.ledger.settle(ticket, BudgetUsage(tokens=113)))
        row = self.client.get(self.url).json()
        self.assertEqual(row["used"]["tokens"], 112)
        self.assertEqual(row["remaining"]["tokens"], 19888)
        self.assertEqual(row["charges"][0]["measurement"], "estimated")
        self.assertEqual(len(row["charges"]), 1)

    def test_task_total_does_not_reset_when_selecting_a_run(self):
        self.reserve("search", search_rounds=1)
        with closing(connect(self.path)) as db:
            db.execute("INSERT INTO runs(run_id,task_id,kind,created_at,updated_at) VALUES ('r',?,'execute',1,1)",
                       (self.task,))
        ticket = self.reserve("compute", "r", execution_ms=2000)
        asyncio.run(self.ledger.settle(ticket, BudgetUsage(execution_ms=901), download_ms=510, scheduling_ms=100))
        record = self.client.get(self.url + "?run_id=r").json()
        self.assertEqual(record["reserved"]["search_rounds"], 1)
        charge, = record["charges"]
        self.assertEqual((charge["download_ms"], charge["scheduling_ms"]), (510, 100))
        other = self.client.post("/api/tasks", json={}).json()["id"]
        self.assertEqual(self.client.get(f"/api/tasks/{other}/budget?run_id=r").status_code, 404)
        self.assertEqual(self.client.get("/api/tasks/no/budget").status_code, 404)

    def test_each_dimension_parks_active_task_and_blocks_the_next_call(self):
        for field in BudgetUsage.model_fields:
            with self.subTest(field=field), closing(connect(self.path)) as db:
                task = self.client.post("/api/tasks", json={}).json()["id"]
                db.execute("UPDATE tasks SET status='RESEARCHING' WHERE task_id=?", (task,))
                key = "budget:" + task
                data = json.loads(db.execute("SELECT value_json FROM settings WHERE key=?", (key,)).fetchone()[0])
                data["budget"]["max_" + field] = 2
                db.execute("UPDATE settings SET value_json=? WHERE key=?", (json.dumps(data), key))
                self.task = task
                with self.assertRaises(BudgetExceeded) as caught:
                    self.reserve("over", **{field: 3})
                self.assertEqual(caught.exception.dimension, field)
                with self.assertRaises(BudgetExceeded):
                    self.reserve("another", tokens=1)
                detail = self.client.get("/api/tasks/" + task).json()
                self.assertEqual((detail["status"], detail["waiting_reason"]), ("WAITING_USER", "budget_exhausted"))
                self.assertIn(field, self.ledger.read(task).exhausted)

    def test_real_turn_reports_exact_tokens_and_unknown_price_without_prompt(self):
        policy = AsyncMock()
        policy.database = self.path
        policy.reserve = lambda task_id: None
        backend = AsyncMock()
        backend.run.return_value = AgentTurn("answer", total_tokens=27)
        model = MeteredModel(TaskModel(backend, policy, self.task))
        with patch.dict(os.environ, {"REPROAGENT_MODEL_USD_MICROS_PER_1K_TOKENS": ""}):
            asyncio.run(model.run("private fixture prompt"))
        response = self.client.get(self.url)
        self.assertNotIn("private fixture", response.text)
        data = response.json()
        self.assertEqual(data["used"]["tokens"], 27)
        self.assertIsNone(data["used"]["cost_usd_micros"])
        self.assertEqual(data["charges"][0]["measurement"], "actual")
