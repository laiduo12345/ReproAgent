import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient

from reproagent.api.main import create_app
from reproagent.application.verification.oracle import MANIFEST
from reproagent.application.verification.report import chunks
from reproagent.domain.models import ArtifactRef, GoalCardVersion, OracleFile
from reproagent.infrastructure.storage import LocalArtifactStore
from reproagent.infrastructure.agent.outbound import OutboundPolicy
from reproagent.infrastructure.storage.database import connect
from reproagent.worker.__main__ import stub_worker


class RunActionsTests(TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / "tasks.db"
        self.app = create_app(self.db)
        self.client = self.enterContext(TestClient(self.app))

    def confirm_source_goal(self):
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

    def complete_run(self, research_worker=None):
        self.work(research_worker)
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

    def work(self, worker=None):
        self.assertTrue(asyncio.run((worker if worker is not None else stub_worker(self.db)).run_once()))

    def prepare_run(self):
        self.confirm_source_goal()
        self.complete_run()

    def test_two_distinct_intents_keep_original_report_and_bill(self):
        self.prepare_run()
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
        self.prepare_run()
        other = self.client.post("/api/tasks", json={}).json()["id"]
        url = "/api/tasks/" + other
        self.assertEqual(self.client.post(self.rerun.replace(self.task, other), json=self.intent).status_code, 404)
        self.assertEqual(self.client.post(url + "/clone", json=self.copy).status_code, 404)
        self.assertEqual(self.client.post(self.url + "/clone", json={**self.copy,"source_run_id":"bad"}).status_code,404)
        (self.db.parent / "artifacts" / self.oracle).unlink()
        self.assertEqual(self.client.post(self.rerun, json=self.intent).status_code, 409)
        self.assertEqual(len(self.get("/runs")), 1)

    def test_clone_resets_confirmation_limits_and_artifact_ownership(self):
        self.prepare_run()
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

    def test_legacy_goal_only_clone_uses_original_input_and_does_not_copy_late_upload(self):
        self.prepare_run()
        with closing(connect(self.db)) as db:
            db.execute("""
                DELETE FROM settings WHERE key = 'goal-inputs:' || (
                    SELECT confirmation_id FROM confirmations WHERE task_id=? AND target_kind='goal'
                )
            """, (self.task,))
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

    def test_goal_only_clone_excludes_uploads_in_the_confirmation_millisecond(self):
        self.confirm_source_goal()
        with closing(connect(self.db)) as db:
            confirmed_at, = db.execute("""
                SELECT confirmed_at FROM confirmations WHERE task_id=? AND target_kind='goal'
            """, (self.task,)).fetchone()
        with patch("reproagent.api.tasks.datetime") as upload_clock:
            upload_clock.now.return_value = datetime.fromtimestamp(confirmed_at / 1000, UTC)
            for name, content in (("input.csv", b"replaced after confirmation"), ("late.txt", b"late")):
                later = self.client.post(self.url + "/attachments", files={"file": (name, content)})
                self.assertEqual(later.status_code, 201, later.text)

        body = {"command_id": "clone-goal-frozen", "expected_revision": self.get()["revision"],
                "goal_version": self.goal}
        with TestClient(create_app(self.db)) as restarted:
            created = restarted.post(self.url + "/clone", json=body)
        self.assertEqual(created.status_code, 201, created.text)
        clone = created.json()
        self.assertEqual(clone["origin"]["copied_inputs"], ["input.csv"])
        base = "/api/tasks/" + clone["task_id"]
        attachment, = self.get("/messages", base)[0]["attachments"]
        self.assertEqual(self.client.get(base + "/artifacts/" + attachment["artifact_id"]).content, b"i\n1\n")

    def test_report_clone_copies_frozen_input_versions_and_skips_expired_ones(self):
        self.confirm_source_goal()
        frozen = []
        for name, content in (("input.csv", b"i\n2\n"), ("notes.txt", b"run notes")):
            uploaded = self.client.post(self.url + "/attachments", files={"file": (name, content)})
            self.assertEqual(uploaded.status_code, 201, uploaded.text)
            attachment, = uploaded.json()["attachments"]
            ref = ArtifactRef(**{field: attachment[field] for field in ArtifactRef.model_fields})
            frozen.append(OracleFile(path=name, artifact=ref))

        worker = stub_worker(self.db)
        agent = worker.workflow.research
        draft = agent.research
        store = LocalArtifactStore(self.db)

        async def research_with_frozen_inputs(context, goal):
            result = await draft(context, goal)
            oracle = result.oracle_draft
            content = json.dumps({
                "schema_version": 1, "script": oracle.files[0].path, "inputs": [item.path for item in frozen],
            }).encode()
            manifest = await store.publish(chunks(content), media_type="application/json")
            return replace(result, oracle_draft=oracle.model_copy(update={
                "files": (*oracle.files, OracleFile(path=MANIFEST, artifact=manifest), *frozen),
            }))

        agent.research = research_with_frozen_inputs
        self.complete_run(worker)
        latest = self.client.post(self.url + "/attachments", files={"file": ("input.csv", b"i\n3\n")})
        self.assertEqual(latest.status_code, 201, latest.text)
        self.copy["expected_revision"] = self.get()["revision"]

        created = self.client.post(self.url + "/clone", json=self.copy)
        self.assertEqual(created.status_code, 201, created.text)
        clone = created.json()
        self.assertEqual(clone["origin"]["source_run_id"], self.run_id)
        self.assertEqual(clone["origin"]["package_version"], self.pkg)
        self.assertEqual(clone["origin"]["copied_inputs"], ["input.csv", "notes.txt"])
        base = "/api/tasks/" + clone["task_id"]
        attachments = self.get("/messages", base)[0]["attachments"]
        copied = {item["filename"]: self.client.get(base + "/artifacts/" + item["artifact_id"]).content
                  for item in attachments}
        self.assertEqual(copied, {"input.csv": b"i\n2\n", "notes.txt": b"run notes"})

        (self.db.parent / "artifacts" / frozen[0].artifact.artifact_id).unlink()
        replay = self.client.post(self.url + "/clone", json=self.copy)
        self.assertEqual(replay.status_code, 201, replay.text)
        self.assertEqual(replay.json(), clone)
        expired = self.client.post(self.url + "/clone", json={**self.copy, "command_id": "copy-expired"})
        self.assertEqual(expired.status_code, 201, expired.text)
        self.assertEqual(expired.json()["origin"]["copied_inputs"], ["notes.txt"])
        self.assertEqual(expired.json()["origin"]["skipped_inputs"], ["input.csv"])

    def test_missing_input_is_explained_and_not_copied(self):
        self.prepare_run()
        (self.db.parent / "artifacts" / self.input).unlink()
        reply = self.client.post(self.url + "/clone",json=self.copy).json()
        self.assertEqual(reply["origin"]["skipped_inputs"], ["input.csv"])
        self.assertEqual(reply["origin"]["copied_inputs"], [])
        self.assertEqual(self.get("/messages","/api/tasks/" + reply["task_id"])[0]["attachments"], [])

    def test_clone_needs_fresh_grant_and_rerun_checks_existing_authorization(self):
        self.prepare_run()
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

    def test_clone_replay_returns_original_receipt_after_runtime_scope_changes(self):
        from unittest.mock import patch

        self.prepare_run()
        endpoint = self.url + "/clone"
        services = self.app.state.services()
        before = OutboundPolicy(self.db, "old-scope", "Original destination", 10)
        self.app.state.services = lambda: replace(services, outbound=before)
        old_header = {"X-ReproAgent-Consent": before.scope}
        created = self.client.post(endpoint, json=self.copy, headers=old_header)
        self.assertEqual(created.status_code, 201, created.text)
        receipt = created.json()

        app = create_app(self.db)
        with TestClient(app) as restarted:
            services = app.state.services()
            current = OutboundPolicy(self.db, "changed-scope", "Updated destination", 10)
            app.state.services = lambda: replace(services, outbound=current)
            with patch.object(LocalArtifactStore, "stage_inputs", side_effect=AssertionError("Unexpected copy")):
                replay = restarted.post(endpoint, json=self.copy, headers=old_header)
            self.assertEqual(replay.status_code, 201, replay.text)
            self.assertEqual(replay.json(), receipt)
            old_clone = "/api/tasks/" + receipt["task_id"]
            grant = restarted.get(old_clone + "/consent").json()
            self.assertEqual((grant["state"], grant["scope"], grant["used"]), ("mismatch", before.scope, 0))

            changed = {**self.copy, "expected_revision": self.copy["expected_revision"] + 1}
            conflict = restarted.post(endpoint, json=changed, headers=old_header)
            self.assertEqual(conflict.status_code, 409, conflict.text)
            self.assertEqual(conflict.json()["detail"]["code"], "idempotency_conflict")
            new_intent = {**self.copy, "command_id": "copy-with-current-config"}
            challenge = restarted.post(endpoint, json=new_intent, headers=old_header)
            self.assertEqual(challenge.status_code, 403, challenge.text)
            self.assertEqual(challenge.json()["detail"]["scope"], current.scope)
            self.assertEqual(len(restarted.get("/api/tasks").json()), 2)
            fresh = restarted.post(endpoint, json=new_intent, headers={"X-ReproAgent-Consent": current.scope})
            self.assertEqual(fresh.status_code, 201, fresh.text)
            self.assertNotEqual(fresh.json()["task_id"], receipt["task_id"])
            new_clone = "/api/tasks/" + fresh.json()["task_id"]
            new_grant = restarted.get(new_clone + "/consent").json()
            self.assertEqual((new_grant["state"], new_grant["scope"], new_grant["used"]), ("active", current.scope, 0))

    def test_no_remaining_iterations_rejects_before_enqueue(self):
        self.prepare_run()
        with closing(connect(self.db)) as db:
            db.execute("""UPDATE budget_ledger SET usage_json=json_set(usage_json,'$.iterations',6)
                          WHERE task_id=? AND json_extract(usage_json,'$.iterations')=1""", (self.task,))
        self.assertEqual(self.client.post(self.rerun,json=self.intent).status_code,409)
        self.assertFalse(asyncio.run(stub_worker(self.db).run_once()))
