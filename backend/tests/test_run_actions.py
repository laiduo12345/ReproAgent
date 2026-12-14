import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from fastapi.testclient import TestClient

from reproagent.api.main import create_app
from reproagent.domain.models import GoalCardVersion
from reproagent.infrastructure.agent.outbound import OutboundPolicy
from reproagent.infrastructure.storage.database import connect
from reproagent.worker.__main__ import stub_worker


class RunActionsTests(TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / "tasks.db"
        self.app = create_app(self.db)
        self.client = self.enterContext(TestClient(self.app))
        self.task = self.client.post("/api/tasks", json={
            "prompt":"目标：保留整数\n实际：浮点\n预期：整数",
        }).json()["id"]
        self.url = "/api/tasks/" + self.task
        uploaded = self.client.post(self.url + "/attachments", files={"file": ("input.csv", b"i\n1\n")})
        self.assertEqual(uploaded.status_code, 201, uploaded.text)
        self.input = uploaded.json()["attachments"][0]["artifact_id"]
        limits = self.get("/goal")["budget"]
        patch = self.client.patch(self.url + "/goal", json={
            "expected_revision": self.get()["revision"], "budget": {**limits, "max_iterations": 6},
        })
        self.assertEqual(patch.status_code, 200, patch.text)
        goal = GoalCardVersion.model_validate(patch.json())
        self.goal = goal.reference().model_dump()
        self.assertEqual(self.client.post(self.url + "/goal/confirm", json={
            "expected_revision": self.get()["revision"], "reviewed": self.goal,
        }).status_code, 200)
        self.work()
        draft = self.get("/plan")
        self.oracle = draft["verification_oracle"]["files"][0]["artifact"]["artifact_id"]
        result = self.client.post(self.url + "/plan/confirm", json={
            "expected_revision": self.get()["revision"], "reviewed": draft["reference"],
            "selected_candidate_ids": [draft["candidates"][0]["candidate_id"]],
        }).json()["task"]
        self.run_id = result["latest_run_id"]
        self.pkg = result["package_version"]
        self.work()
        self.rerun = self.url + "/runs/" + self.run_id + "/rerun"
        self.intent = {"command_id":"rerun-a", "package_version": self.pkg, "expected_revision": self.get()["revision"]}
        self.copy = {**self.intent, "command_id":"copy-a", "source_run_id": self.run_id, "goal_version": self.goal}

    def get(self, suffix="", base=None):
        response = self.client.get((base or self.url) + suffix)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def work(self):
        self.assertTrue(asyncio.run(stub_worker(self.db).run_once()))

    def test_two_distinct_intents_keep_original_report_and_bill(self):
        original = "/runs/" + self.run_id
        before = self.get(original)
        report = self.get(original + "/report")
        charges = self.get("/budget?run_id=" + self.run_id)["charges"]
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(lambda _: self.client.post(self.rerun, json=self.intent), range(2)))
        self.assertEqual([reply.status_code for reply in replies], [201, 201])
        self.assertEqual(replies[0].json(), replies[1].json())
        first = replies[0].json()["run_id"]
        self.assertEqual(self.get()["latest_run_id"], first)
        self.assertNotEqual(first, self.run_id)
        self.assertEqual(self.get("/runs/" + first)["source_run_id"], self.run_id)
        self.assertEqual(self.client.post(self.rerun, json={**self.intent,"command_id":"other"}).status_code, 409)
        self.work()
        self.assertEqual(self.get()["status"], "COMPLETED")
        self.assertFalse(asyncio.run(stub_worker(self.db).run_once()))
        with TestClient(create_app(self.db)) as client:
            self.assertEqual(client.post(self.rerun, json=self.intent).json(), replies[0].json())
        second = self.client.post(self.rerun, json={
            **self.intent, "command_id":"rerun-b", "expected_revision":self.get()["revision"],
        })
        self.assertEqual(second.status_code, 201, second.text)
        self.work()
        self.assertEqual(len({self.run_id, first, second.json()["run_id"]}), 3)
        self.assertEqual(self.get(original), before)
        self.assertEqual(self.get(original + "/report"), report)
        self.assertEqual(self.get("/budget?run_id=" + self.run_id)["charges"], charges)
        self.assertEqual(len({r["report"]["artifact_id"] for r in self.get("/runs")}), 3)
        self.assertTrue(all(r["package_version"] == self.pkg for r in self.get("/runs")))
        self.assertEqual(self.get("/budget")["used"]["iterations"], 3)

    def test_cross_task_invalid_and_expired_sources_are_blocked(self):
        other = self.client.post("/api/tasks", json={}).json()["id"]
        url = "/api/tasks/" + other
        self.assertEqual(self.client.post(self.rerun.replace(self.task, other), json=self.intent).status_code, 404)
        self.assertEqual(self.client.post(url + "/clone", json=self.copy).status_code, 404)
        self.assertEqual(self.client.post(self.url + "/clone", json={**self.copy,"source_run_id":"bad"}).status_code,404)
        (self.db.parent / "artifacts" / self.oracle).unlink()
        self.assertEqual(self.client.post(self.rerun, json=self.intent).status_code, 409)
        self.assertEqual(len(self.get("/runs")), 1)

    def test_clone_resets_confirmation_limits_and_artifact_ownership(self):
        before = self.get()
        with ThreadPoolExecutor(max_workers=2) as pool:
            a, b = pool.map(lambda _: self.client.post(self.url + "/clone", json=self.copy), range(2))
        self.assertEqual(a.status_code, 201, a.text)
        self.assertEqual(a.json(), b.json())
        url = "/api/tasks/" + a.json()["task_id"]
        clone = self.get(base=url)
        self.assertEqual(clone["origin"]["task_id"], self.task)
        self.assertEqual(clone["origin"]["source_run_id"], self.run_id)
        self.assertEqual(clone["waiting_reason"], "confirm_goal")
        self.assertIsNone(clone["goal_version"])
        self.assertIsNone(clone["package_version"])
        self.assertIsNone(clone["latest_run_id"])
        self.assertEqual(self.get("/budget",url)["charges"], [])
        self.assertEqual(self.get("/runs",url), [])
        self.assertEqual(self.get("/approvals",url), [])
        copied = self.get("/messages",url)[0]["attachments"][0]["artifact_id"]
        self.assertNotEqual(copied, self.input)
        self.assertEqual(self.client.get(url + "/artifacts/" + copied).content, b"i\n1\n")
        self.assertEqual(self.client.get(self.url + "/artifacts/" + copied).status_code,404)
        self.assertEqual(self.client.get(url + "/artifacts/" + self.input).status_code,404)
        self.assertEqual(self.client.get(url + "/artifacts/" + self.oracle).status_code,404)
        goal = self.get("/goal",url)
        self.assertNotEqual(goal["goal_id"],self.goal["object_id"])
        self.assertEqual(goal["budget"]["max_iterations"],2)
        self.assertEqual(goal["version"],1)
        changed = self.client.patch(url + "/goal",json={"expected_revision":clone["revision"],"goal":"新目标"})
        self.assertEqual(changed.status_code,200,changed.text)
        self.assertEqual(self.get(),before)
        self.assertEqual(self.get("/goal")["content_hash"],self.goal["content_hash"])

    def test_goal_only_clone_uses_original_input_and_does_not_copy_late_upload(self):
        later = self.client.post(self.url + "/attachments", files={"file": ("input.csv", b"later")})
        self.assertEqual(later.status_code, 201, later.text)
        body = {"command_id": "goal-only", "expected_revision": self.get()["revision"], "goal_version": self.goal}
        created = self.client.post(self.url + "/clone", json=body)
        self.assertEqual(created.status_code, 201, created.text)
        url = "/api/tasks/" + created.json()["task_id"]
        copied = self.get("/messages", url)[0]["attachments"][0]["artifact_id"]
        self.assertEqual(self.client.get(url + "/artifacts/" + copied).content, b"i\n1\n")
        self.assertIsNone(self.get(base=url)["origin"]["source_run_id"])
        changed = self.client.post(self.url + "/clone", json={**self.copy, "command_id": "goal-only"})
        self.assertEqual(changed.json()["detail"]["code"], "idempotency_conflict")
        self.assertEqual(self.client.delete(url).status_code, 204)
        self.assertEqual(self.get()["status"], "COMPLETED")

    def test_missing_input_is_explained_and_not_copied(self):
        (self.db.parent / "artifacts" / self.input).unlink()
        reply = self.client.post(self.url + "/clone",json=self.copy).json()
        self.assertEqual(reply["origin"]["skipped_inputs"], ["input.csv"])
        self.assertEqual(reply["origin"]["copied_inputs"], [])
        self.assertEqual(self.get("/messages","/api/tasks/" + reply["task_id"])[0]["attachments"], [])

    def test_clone_needs_fresh_grant_and_rerun_checks_existing_authorization(self):
        services = self.app.state.services()
        policy = OutboundPolicy(self.db, "new-scope", "new consent", 10)
        self.app.state.services = lambda: replace(services, outbound=policy)
        self.assertEqual(self.client.post(self.rerun,json=self.intent).status_code,403)
        self.assertEqual(self.client.post(self.url+"/clone",json=self.copy).status_code,403)
        self.assertEqual(len(self.client.get("/api/tasks").json()),1)
        result = self.client.post(self.url+"/clone",json=self.copy,headers={"X-ReproAgent-Consent":"new-scope"})
        self.assertEqual(result.status_code,201,result.text)
        grant = self.get("/consent","/api/tasks/"+result.json()["task_id"])
        self.assertEqual((grant["used"],grant["scope"]),(0,"new-scope"))
        self.assertEqual(self.get("/consent"),{"state":"offline"})

    def test_no_remaining_iterations_rejects_before_enqueue(self):
        with closing(connect(self.db)) as db:
            db.execute("""UPDATE budget_ledger SET usage_json=json_set(usage_json,'$.iterations',6)
                          WHERE task_id=? AND json_extract(usage_json,'$.iterations')=1""", (self.task,))
        self.assertEqual(self.client.post(self.rerun,json=self.intent).status_code,409)
        self.assertFalse(asyncio.run(stub_worker(self.db).run_once()))
