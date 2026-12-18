import asyncio
import json
import unittest
from dataclasses import replace
from difflib import unified_diff
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock
from uuid import uuid4
from zipfile import ZipFile

from fastapi.testclient import TestClient

from wait_clarification import settled

from reproagent.api.main import create_app
from reproagent.application.agents.execution import ExecutionAgent
from reproagent.application.verification.oracle import MANIFEST
from reproagent.application.verification.packager import ReproductionPackager
from reproagent.application.verification.report import ReportBuilder, chunks
from reproagent.domain.enums import RunStatus, VerificationStageStatus, VerificationVerdict
from reproagent.domain.models import (
    ArtifactRef, AssertionResult, CandidateSolution, EnvironmentSpec, ExecutionScope, GoalCardVersion,
    OracleFile, OracleSpec, VerificationResult, VerificationStage,
)
from reproagent.domain.ports import CommandOutput, ExecutionOutcome, ResearchResult
from reproagent.infrastructure.agent.adapters import AgentTurn
from reproagent.infrastructure.storage import EventRepository, LocalArtifactStore
from reproagent.infrastructure.storage.jobs import JobRepository
from reproagent.infrastructure.storage.task_repository import TaskRepository
from reproagent.worker.__main__ import stub_worker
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
        task = settled(client, path)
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


_SOURCE = b"value = 0\nprint(f'value={value}')\nraise SystemExit(0 if value == 1 else 1)\n"
_CANDIDATES = {"fixture-unresolved": 2, "fixture-verified": 1}
_ORACLE = b"""import json
import sys
from pathlib import Path

value = Path("reproduce.py").read_text().splitlines()[0].split(" = ")[1]
expected = "0" if sys.argv[-1] == "baseline" else "1"
passed = value == expected
print(json.dumps({"assertions": [{"id": "fixture-value", "passed": passed,
                                 "expected": expected, "observed": value}]}))
raise SystemExit(0 if passed else 1)
"""


class CandidateHistoryDrill(unittest.TestCase):
    def setUp(self):
        self.db = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        self.client = self.enterContext(TestClient(create_app(self.db)))
        self.store = LocalArtifactStore(self.db)

    def json_response(self, response, status=200):
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def _candidate_bytes(self, run_id, candidate):
        marker = f"{run_id}/{candidate}".encode()
        value = str(_CANDIDATES[candidate]).encode()
        updated = _SOURCE.replace(b"value = 0", b"value = " + value) + b"# " + marker + b"\n"
        patch = "".join(unified_diff(_SOURCE.decode().splitlines(keepends=True), updated.decode().splitlines(keepends=True),
                                     fromfile="a/reproduce.py", tofile="b/reproduce.py")).encode()
        return updated, b"diff --git a/reproduce.py b/reproduce.py\n" + patch, marker, marker + b" value=" + value

    def fixture_worker(self, input_ref):
        worker = stub_worker(self.db)
        flow = worker.workflow
        sandbox = flow.sandbox
        create_baseline = sandbox.create
        run_baseline = flow.verification.run_baseline

        async def create_seeded(environment, scope, *, ttl_ms):
            box = await create_baseline(environment, scope, ttl_ms=ttl_ms)
            await sandbox.write_file(box, "reproduce.py", _SOURCE)
            return box

        async def record_baseline(context, package):
            outcome = await run_baseline(context, package)
            baseline_check = AssertionResult(assertion_id="fixture-value", passed=True, expected="0", observed="0")
            return replace(outcome, baseline_reproduction=outcome.baseline_reproduction.model_copy(
                update={"assertions": (baseline_check,)},
            ))

        async def research(context, goal):
            oracle = await self.store.publish(chunks(_ORACLE), media_type="text/x-python")
            inputs = json.dumps({"schema_version": 1, "script": "oracle.py", "inputs": ["reproduce.py"]}).encode()
            manifest = await self.store.publish(chunks(inputs), media_type="application/json")
            return ResearchResult(
                evidence=(), candidates=tuple(CandidateSolution(
                    candidate_id=candidate, title=candidate, steps=("Update the fixture value.",),
                    derivation="Deterministic local acceptance fixture.",
                ) for candidate in _CANDIDATES),
                environment_spec=EnvironmentSpec(base_image="python:3.12-slim", python_version="3.12",
                                                cpu_millicores=500, memory_bytes=256 * 1024**2),
                reproduction_steps=("python reproduce.py",), proposed_scope=ExecutionScope(writable_paths=("reproduce.py",)),
                oracle_draft=OracleSpec(files=(OracleFile(path="oracle.py", artifact=oracle),
                                               OracleFile(path=MANIFEST, artifact=manifest),
                                               OracleFile(path="reproduce.py", artifact=input_ref)),
                                        failure_assertions=("fixture-value",), acceptance_assertions=("fixture-value",)),
            )

        async def run_attempt(context, package, attempt):
            # Each newly cloned workspace must start with the identical baseline contents.
            before = await sandbox.read_file(attempt.sandbox_id, "reproduce.py", start=0, stop=4096)
            self.assertEqual(before, _SOURCE)
            updated, patch, log, _ = self._candidate_bytes(context.run_id, attempt.candidate_id)
            await sandbox.write_file(attempt.sandbox_id, "reproduce.py", updated)
            published_patch = await self.store.publish(chunks(patch), media_type="text/x-diff")
            published_log = await self.store.publish(chunks(log), media_type="text/plain")
            return ExecutionOutcome(attempt=attempt.model_copy(update={
                "status": RunStatus.FINISHED, "patch": published_patch, "artifacts": (published_log,),
            }))

        async def verify_attempt(context, package, baseline, attempt):
            updated, _, _, expected_evidence = self._candidate_bytes(context.run_id, attempt.candidate_id)
            observed = await sandbox.read_file(attempt.sandbox_id, "reproduce.py", start=0, stop=4096)
            self.assertEqual(observed, updated)
            value = observed.splitlines()[0].split(b" = ")[1].decode()
            passed = value == "1"
            evidence = await self.store.publish(chunks(expected_evidence), media_type="text/plain")
            return VerificationResult(
                verification_id=uuid4().hex, baseline_id=attempt.baseline_id, attempt_id=attempt.attempt_id,
                verdict=VerificationVerdict.VERIFIED_CONDITIONAL if passed else VerificationVerdict.REPRODUCED_UNRESOLVED,
                environment_setup=baseline.environment_setup, baseline_reproduction=baseline.baseline_reproduction,
                fix_verification=VerificationStage(
                    status=VerificationStageStatus.PASSED if passed else VerificationStageStatus.FAILED,
                    artifacts=(evidence,), assertions=(AssertionResult(
                        assertion_id="fixture-value", passed=passed, expected="1", observed=value, evidence=evidence,
                    ),),
                ),
            )

        sandbox.create = create_seeded
        flow.research.research = research
        flow.execution.run_attempt = run_attempt
        flow.verification.run_baseline = record_baseline
        flow.verification.verify_attempt = verify_attempt
        flow.reports = ReportBuilder(self.store)
        flow.packager = ReproductionPackager(self.store)
        return worker

    def _get(self, suffix):
        return self.json_response(self.client.get(self.url + suffix))

    def _download(self, url, ref):
        payload = self.client.get(url)
        self.assertEqual(payload.status_code, 200, payload.text[:300] if not payload.is_success else "")
        self.assertEqual(len(payload.content), ref["size_bytes"])
        self.assertEqual(sha256(payload.content).hexdigest(), ref["sha256"])
        return payload.content

    def _read_run(self, run_id):
        endpoint = f"/runs/{run_id}"
        detail = self._get(endpoint)
        summary = self._get(endpoint + "/report")
        report = self._download(self.url + "/artifacts/" + summary["report"]["artifact_id"], summary["report"])
        archive = self._download(self.url + endpoint + "/reproduction-package", summary["reproduction_package"])
        return detail, summary, report, archive

    def _check_archive(self, run):
        detail, summary, raw_report, archive = run
        report = json.loads(raw_report)
        run_id = detail["run_id"]
        self.assertEqual((report["task_id"], report["run_id"]), (self.task_id, run_id))
        self.assertEqual(report["baseline"]["package_version"], self.package)
        attempts = {item["candidate_id"]: item for item in report["attempts"]}
        self.assertEqual(len(report["attempts"]), len(_CANDIDATES))
        self.assertEqual(len(report["verifications"]), len(_CANDIDATES))
        self.assertEqual(set(attempts), set(_CANDIDATES))
        self.assertEqual(len({item["sandbox_id"] for item in attempts.values()}), 2)
        self.assertEqual({item["baseline_id"] for item in attempts.values()}, {report["baseline"]["baseline_id"]})
        results = {item["attempt_id"]: item for item in report["verifications"]}
        by_candidate = {row["attempt"]["candidate_id"]: row for row in detail["attempts"]}
        outputs = set()
        with ZipFile(BytesIO(archive)) as bundle:
            self.assertEqual(bundle.read("report.json"), raw_report)
            manifest = json.loads(bundle.read("run-manifest.json"))
            self.assertEqual(manifest["package_content_hash"], self.package["content_hash"])
            self.assertEqual(manifest["report_sha256"], summary["report"]["sha256"])
            for candidate, attempt in attempts.items():
                result = results[attempt["attempt_id"]]
                self.assertEqual(by_candidate[candidate], {"attempt": attempt, "verification": result})
                self.assertEqual(attempt["run_id"], run_id)
                verdict = "VERIFIED_CONDITIONAL" if _CANDIDATES[candidate] == 1 else "REPRODUCED_UNRESOLVED"
                self.assertEqual(result["verdict"], verdict)
                _, patch, log, evidence = self._candidate_bytes(run_id, candidate)
                log_ref, = attempt["artifacts"]
                assertion_ref, = result["fix_verification"]["artifacts"]
                for ref, payload in ((attempt["patch"], patch), (log_ref, log), (assertion_ref, evidence)):
                    self.assertEqual(self._download(self.url + "/artifacts/" + ref["artifact_id"], ref), payload)
                    self.assertEqual(bundle.read("artifacts/" + ref["sha256"]), payload)
                    outputs.add(ref["sha256"])
            primary = attempts["fixture-verified"]
            self.assertEqual(report["primary_verification_id"], results[primary["attempt_id"]]["verification_id"])
            self.assertEqual(bundle.read("changes.patch"), self._candidate_bytes(run_id, "fixture-verified")[1])
            self.assertEqual(manifest["patch"]["sha256"], primary["patch"]["sha256"])
            packaged = {name.removeprefix("artifacts/") for name in bundle.namelist() if name.startswith("artifacts/")}
            shared = {file["artifact"]["sha256"] for file in report["replay"]["oracle"]["files"]}
            self.assertEqual(packaged, shared | outputs)
        self.assertEqual(len(outputs), 6)
        return outputs

    def test_multicandidate_report_archive_rerun_and_clone_preserve_history(self):
        task = self.json_response(self.client.post("/api/tasks", json={
            "prompt": "目标：保留整数\n实际：value=0\n预期：value=1",
        }), 201)
        self.task_id = task["id"]
        self.url = "/api/tasks/" + self.task_id
        upload = self.json_response(self.client.post(self.url + "/attachments", files={
            "file": ("reproduce.py", _SOURCE),
        }), 201)
        attachment, = upload["attachments"]
        input_ref = ArtifactRef(**{key: attachment[key] for key in ArtifactRef.model_fields})
        limits = self._get("/goal")["budget"]
        goal = GoalCardVersion.model_validate(self.json_response(self.client.patch(self.url + "/goal", json={
            "expected_revision": self._get("")["revision"], "budget": {**limits, "max_iterations": 6},
        }))).reference().model_dump()
        self.json_response(self.client.post(self.url + "/goal/confirm", json={
            "reviewed": goal, "expected_revision": self._get("")["revision"],
        }))
        worker = self.fixture_worker(input_ref)
        self.assertTrue(asyncio.run(worker.run_once()))
        plan = self._get("/plan")
        confirmed = self.json_response(self.client.post(self.url + "/plan/confirm", json={
            "reviewed": plan["reference"], "expected_revision": self._get("")["revision"],
            "selected_candidate_ids": list(_CANDIDATES),
        }))["task"]
        first_id = confirmed["latest_run_id"]
        self.package = confirmed["package_version"]
        self.assertTrue(asyncio.run(worker.run_once()))
        original = self._read_run(first_id)
        original_outputs = self._check_archive(original)
        original_bill = self._get(f"/budget?run_id={first_id}")["charges"]
        self.assertTrue(original_bill)

        endpoint = f"{self.url}/runs/{first_id}/rerun"
        intent = {"command_id": "rerun-candidates", "expected_revision": self._get("")["revision"],
                  "package_version": self.package}
        repeated = self.json_response(self.client.post(endpoint, json=intent), 201)
        self.assertEqual(self.json_response(self.client.post(endpoint, json=intent), 201), repeated)
        second_id = repeated["run_id"]
        self.assertNotEqual(first_id, second_id)
        self.assertTrue(asyncio.run(self.fixture_worker(input_ref).run_once()))
        self.assertFalse(asyncio.run(stub_worker(self.db).run_once()))
        rerun = self._read_run(second_id)
        new_outputs = self._check_archive(rerun)
        self.assertTrue(original_outputs.isdisjoint(new_outputs))
        self.assertEqual(rerun[0]["source_run_id"], first_id)
        self.assertEqual(rerun[0]["package_version"], self.package)
        self.assertEqual([entry["run_id"] for entry in self._get("/runs")], [second_id, first_id])
        self.assertEqual(self._read_run(first_id), original)
        self.assertEqual(self._get(f"/budget?run_id={first_id}")["charges"], original_bill)
        self.assertEqual(self._get("/budget")["used"]["iterations"], 4)
        with TestClient(create_app(self.db)) as reopened:
            self.assertEqual(self.json_response(reopened.get(self.url + f"/runs/{first_id}")), original[0])

        command = {"command_id": "clone-original-report", "expected_revision": self._get("")["revision"],
                   "goal_version": goal, "package_version": self.package, "source_run_id": first_id}
        clone = self.json_response(self.client.post(self.url + "/clone", json=command), 201)
        clone_url = "/api/tasks/" + clone["task_id"]
        created = self.json_response(self.client.get(clone_url))
        self.assertEqual((created["status"], created["waiting_reason"]), ("WAITING_USER", "confirm_goal"))
        self.assertEqual(clone["origin"]["source_run_id"], first_id)
        self.assertIsNone(created["package_version"])
        self.assertEqual(self.json_response(self.client.get(clone_url + "/runs")), [])
        self.assertEqual(self.json_response(self.client.get(clone_url + "/budget"))["charges"], [])
        cloned_input, = self.json_response(self.client.get(clone_url + "/messages"))[0]["attachments"]
        self.assertNotEqual(cloned_input["artifact_id"], input_ref.artifact_id)
        self.assertEqual(self._download(clone_url + "/artifacts/" + cloned_input["artifact_id"], cloned_input), _SOURCE)
        self.assertEqual(self.client.get(clone_url + f"/runs/{first_id}/report").status_code, 404)
        isolated_refs = [original[1]["report"], original[1]["reproduction_package"],
                         *(row["attempt"]["patch"] for row in original[0]["attempts"])]
        for ref in isolated_refs:
            self.assertEqual(self.client.get(clone_url + "/artifacts/" + ref["artifact_id"]).status_code, 404)

        lost = next(row["attempt"]["patch"] for row in original[0]["attempts"]
                    if row["attempt"]["candidate_id"] == "fixture-unresolved")
        (self.db.parent / "artifacts" / lost["artifact_id"]).unlink()
        (self.db.parent / "artifacts" / input_ref.artifact_id).unlink()
        self.assertEqual(self.client.get(self.url + "/artifacts/" + lost["artifact_id"]).status_code, 404)
        history = self._read_run(first_id)
        expired, = [ref for ref in history[0]["artifacts"] if ref["artifact_id"] == lost["artifact_id"]]
        self.assertEqual((expired["available"], expired["unavailable_reason"]), (False, "missing"))
        self.assertEqual(history[1:], original[1:])
        self.assertEqual(self._read_run(second_id)[1:], rerun[1:])
        expired_clone = self.json_response(self.client.post(self.url + "/clone", json={
            **command, "command_id": "clone-expired-input",
        }), 201)
        self.assertEqual(expired_clone["origin"]["skipped_inputs"], ["reproduce.py"])
        self.assertEqual(expired_clone["origin"]["copied_inputs"], [])
        print("History drill: two runs, four attempt bundles, original report and ZIP unchanged, "
              "clone awaiting confirmation and expired input identified.", flush=True)
