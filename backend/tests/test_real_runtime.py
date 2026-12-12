import asyncio
import io
import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zipfile import ZipFile

from fastapi.testclient import TestClient

from reproagent.api.main import create_app
from reproagent.infrastructure.agent.adapters import AgentTurn
from reproagent.infrastructure.agent.runtime import RuntimeConfigurationError
from reproagent.infrastructure.storage import EventRepository
from reproagent.worker.runtime import real_worker
from reproagent.worker.stubs import FakeSandbox

from test_verification import assertion_report, result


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
        self.mounted = {}
        self.expected = b"approved failure"
        self.closed = False

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        self.closed = True
        if self._workspaces:
            raise AssertionError("A sandbox was not destroyed.")

    async def mount_readonly(self, sandbox_id, path, artifact):
        self.mounted.setdefault(sandbox_id, {})[path] = artifact.sha256

    async def apply_patch(self, sandbox_id, patch):
        if patch != _PATCH.encode():
            raise AssertionError("Unexpected fixture patch")
        await self.write_file(sandbox_id, "reproduce.py", b"print('after')\n")

    async def export_diff(self, sandbox_id):
        return _PATCH.encode()

    async def exec_cmd(self, sandbox_id, argv, *, timeout_ms, cwd=".", on_output=None):
        if argv[:4] == ("python", "-I", "-B", "-c"):
            return result(json.dumps(self.mounted[sandbox_id]).encode())
        files = self._workspace(sandbox_id)
        if files["sample.csv"] != _SAMPLE:
            raise AssertionError("The run used different bytes from the approved attachment.")
        if argv[-1] == "baseline":
            return assertion_report(("reproduced", True))
        if argv[-1] == "fix":
            return assertion_report(("fixed", files["reproduce.py"] == b"print('after')\n"))
        if argv != ("python", "reproduce.py"):
            raise AssertionError("Unexpected reproduction command")
        return result(code=1, stderr=self.expected)


class RealRuntimeTests(unittest.TestCase):
    def test_real_process_reports_missing_model_config_without_stub_fallback(self):
        database = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        with patch.dict(os.environ, {"REPROAGENT_API_MODE": "real", "REPROAGENT_MODEL_BACKEND": ""}):
            with self.assertRaisesRegex(RuntimeConfigurationError, "REPROAGENT_MODEL_BACKEND"):
                with TestClient(create_app(database, clarify=None)):
                    self.fail("The API silently started without its model configuration.")
            with self.assertRaisesRegex(RuntimeConfigurationError, "REPROAGENT_MODEL_BACKEND"):
                real_worker(database)
        self.assertFalse(database.exists())

    def test_real_assembly_freezes_uploaded_bytes_and_reports_positive_and_negative_controls(self):
        for verified in (True, False):
            with self.subTest(verified=verified), TemporaryDirectory() as folder:
                database = Path(folder) / "tasks.sqlite3"
                model = AsyncMock()
                source = AsyncMock()
                source.search.return_value = [{"url": "https://example.org/reference", "excerpt": "Use an integer parser."}]
                instances = []

                def provider(**kwargs):
                    sandbox = FixtureSandbox(**kwargs)
                    sandbox.expected = b"approved failure" if verified else b"different failure"
                    instances.append(sandbox)
                    return sandbox

                async def respond(prompt):
                    if "Extract goal" in prompt:
                        data = json.loads(prompt.split("Input data:\n", 1)[1])
                        message_id = data["conversation"][-1]["id"]
                        return AgentTurn(json.dumps({"facts": [
                            {"field_path": name, "fact": {"value": value, "level": "confirmed", "source_refs": [message_id]}}
                            for name, value in (("goal", "Preserve uploaded IDs"), ("observed_behavior", "approved failure"),
                                                ("expected_behavior", "fixed"))
                        ]}))
                    if "Propose bounded fixes" in prompt:
                        data = json.loads(prompt.split("Input data:\n", 1)[1])
                        self.assertEqual([item["path"] for item in data["workspace_inputs"]], ["reproduce.py", "sample.csv"])
                        return AgentTurn(json.dumps({
                            "candidates": [{"candidate_id": "fix", "title": "Preserve IDs", "steps": ["Update the parser."],
                                            "evidence_ids": ["source-1"]}],
                            "environment_spec": {"base_image": "python:3.12-slim", "cpu_millicores": 1000,
                                                 "memory_bytes": 134217728},
                            "reproduction_steps": ["python reproduce.py"],
                            "proposed_scope": {"writable_paths": ["reproduce.py"]},
                            "oracle": {"path": "oracle.py", "script": "raise SystemExit(1)",
                                       "failure_assertions": ["reproduced"], "acceptance_assertions": ["fixed"]},
                        }))
                    self.assertIn("approved_candidate", prompt)
                    return AgentTurn(json.dumps({"patch": _PATCH}))

                model.run.side_effect = respond
                with (patch.dict(os.environ, {"REPROAGENT_API_MODE": "real", "REPROAGENT_WHEELHOUSE": ""}),
                      patch("reproagent.api.main.model_backend", return_value=model),
                      patch("reproagent.worker.runtime.model_backend", return_value=model),
                      patch("reproagent.worker.runtime.sys", SimpleNamespace(platform="linux")),
                      patch("reproagent.worker.runtime.shutil.which", return_value="docker"),
                      patch.object(Path, "is_socket", return_value=True),
                      patch("reproagent.worker.runtime.DockerSandboxProvider", side_effect=provider),
                      patch("reproagent.worker.runtime.CommunityResearch", return_value=source),
                      TestClient(create_app(database, clarify=None)) as client):
                    worker = real_worker(database)
                    task = client.post("/api/tasks", json={}).json()
                    path = "/api/tasks/" + task["id"]
                    self.assertEqual(client.post(path + "/attachments", files={"file": ("sample.csv", b"id\n1\n")}).status_code, 201)
                    upload = client.post(path + "/attachments", files={"file": ("sample.csv", _SAMPLE)})
                    self.assertEqual(upload.status_code, 201, upload.text)
                    attachment = upload.json()["attachments"][0]
                    self.assertEqual(client.post(path + "/attachments",
                        files={"file": ("reproduce.py", b"print('before')\n")}).status_code, 201)
                    goal = client.get(path + "/goal").json()
                    goal_confirm = client.post(path + "/goal/confirm", json={
                        "reviewed": {**{key: goal[key] for key in ("version", "content_hash")}, "object_id": goal["goal_id"]},
                        "expected_revision": client.get(path).json()["revision"],
                    })
                    self.assertEqual(goal_confirm.status_code, 200, goal_confirm.text)
                    self.assertTrue(asyncio.run(worker.run_once()))
                    plan = client.get(path + "/plan").json()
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
                    summary = client.get(f"{path}/runs/{run_id}/report")
                    self.assertEqual(summary.status_code, 200, summary.text)
                    verdict = "VERIFIED_CONDITIONAL" if verified else "NOT_REPRODUCED"
                    self.assertEqual(summary.json()["verification"]["verdict"], verdict)
                    if verified:
                        stage_rows = EventRepository(database).list_after(task["id"])
                        stages = [item.payload["stage"] for item in stage_rows if item.type == "execution.stage_changed"]
                        self.assertEqual(stages, ["environment_setup", "baseline_reproduction", "solution_execution", "independent_verification"])
                    archive = client.get(f"{path}/runs/{run_id}/reproduction-package")
                    with ZipFile(io.BytesIO(archive.content)) as zipped:
                        self.assertEqual(zipped.read("artifacts/" + sample["sha256"]), _SAMPLE)
                        self.assertEqual("changes.patch" in zipped.namelist(), verified)
                    self.assertTrue(all(sandbox.closed for sandbox in instances))
                    self.assertEqual(instances[-1].owner.run_id, run_id)
