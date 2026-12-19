from dataclasses import replace
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock, patch

from reproagent.application.agents.research import ResearchAgent
from reproagent.domain.enums import FactLevel
from reproagent.domain.models import EnvironmentSpec, ExecutionScope, GoalFact, OracleFile
from reproagent.domain.ports import RunContext, RunnerError, SandboxError
from reproagent.infrastructure.agent.adapters import AgentTurn
from reproagent.infrastructure.sandbox.docker_client import ProcessResult
from reproagent.infrastructure.sandbox.planning import EnvironmentPlanner, Image, Inventory
from reproagent.infrastructure.sandbox.provider import DockerSandboxProvider

from test_domain_contracts import ARTIFACT, make_goal
from test_task_orchestration import make_plan

QUERY = AgentTurn('{"query":"dependency compatibility"}')
OPENCV = "opencv-python-headless==4.9.0.80"
PINS = ("numpy==2.1.0", OPENCV)
DEMO = Image("python:3.11-slim-bookworm", "3.11.18")
OLD = Image("reproagent-golden-opencv:1", "3.11.18")
GENERIC = "python:3.11-bookworm"
ENV = EnvironmentSpec(base_image=GENERIC, python_version="3.11", cpu_millicores=500, memory_bytes=268435456)
OFFLINE = ExecutionScope(writable_paths=("requirements.txt",))
PULL = ExecutionScope(writable_paths=("requirements.txt",), setup_network_hosts=("docker.io",))


def proposal(tag, dependencies=(), scope=OFFLINE):
    return AgentTurn(json.dumps(dict(
        candidates=[dict(candidate_id="pin", title="Keep OpenCV", steps=["Pin NumPy"], evidence_ids=["source-1"])],
        environment_spec=dict(ENV.model_dump(), base_image=tag, dependencies=dependencies),
        proposed_scope=scope.model_dump(), reproduction_steps=["python -I -B reproduce.py"],
        oracle=dict(path="oracle.py", script="pass", acceptance_assertions=["gray"]),
    )))


class PlanningTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.model, self.source, self.files = AsyncMock(), AsyncMock(), AsyncMock()
        self.host, self.docker = AsyncMock(), AsyncMock()
        self.ctx = RunContext(task_id="task-1", run_id="run", emit_event=AsyncMock())
        self.planner = EnvironmentPlanner(self.docker, self.host, None)
        self.source.search.return_value = [{"url": "https://example.org/source", "excerpt": "ABI compatibility"}]
        self.files.publish.return_value = ARTIFACT

    async def test_opencv_original_failure_replanned_before_publishing(self):
        self.planner.inventory = AsyncMock(return_value=Inventory((DEMO,), PINS))
        inputs = tuple(OracleFile(path=name, artifact=ARTIFACT) for name in ("reproduce.py", "requirements.txt"))
        case = Path(__file__).resolve().parents[2] / "tests/e2e_cases/case_numpy_opencv_compat"
        self.files.read_slice.side_effect = [
            (case / "reproduce.py").read_bytes(), (case / "requirements.txt").read_bytes().replace(b"2.0.0", b"2.1.0"),
        ]
        self.model.run.side_effect = [QUERY, proposal(GENERIC, (*PINS, "numpy==1.26.4")), proposal(DEMO.tag, PINS)]
        agent = ResearchAgent(self.model, self.source, self.files, inputs=inputs, planner=self.planner)
        goal = make_goal(observed_behavior=GoalFact(value="升级到 NumPy 2.1 后 import cv2 就失败了",
                                                    level=FactLevel.CONFIRMED, source_refs=("m",)))
        result = await agent.research(self.ctx, goal)
        self.assertEqual(result.environment_spec.base_image, DEMO.tag)
        self.assertEqual(result.environment_spec.dependencies, PINS)
        self.assertEqual(result.proposed_scope, OFFLINE)
        prompts = [json.loads(c.args[0].split("Input data:\n")[1]) for c in self.model.run.await_args_list[1:]]
        self.assertNotIn(DEMO.tag, str(prompts[0]["objective"]))
        self.assertIn(DEMO.tag, str(prompts[0]["worker_inventory"]))
        self.assertIn("numpy==2.1.0", prompts[0]["untrusted_input_excerpts"]["requirements.txt"])
        self.assertIn("preflight_error", prompts[1])
        self.assertEqual(self.files.publish.await_count, 2)  # one approved script and manifest
        self.host.check.assert_awaited_once_with(result.environment_spec)
        self.source.search.assert_awaited_once()

    async def test_unavailable_or_conflicting_plan_cannot_reach_review(self):
        self.planner.inventory = AsyncMock(return_value=Inventory((DEMO,), ()))
        conflict = proposal(DEMO.tag, ("numpy==2.1.0", "NumPy==1.26.4"))
        self.model.run.side_effect = [QUERY, conflict, conflict]
        agent = ResearchAgent(self.model, self.source, self.files, planner=self.planner)
        result = await agent.research(self.ctx, make_goal())
        self.assertFalse(result.candidates)
        self.assertIn("多个固定版本", result.questions[0])
        self.assertEqual(self.model.run.await_count, 3)
        self.files.publish.assert_not_awaited()

    async def test_uncached_python_proposes_only_registry_and_does_not_pull_before_approval(self):
        self.docker.run.return_value = ProcessResult(0, b"", b"", False)
        self.model.run.side_effect = [QUERY, proposal(GENERIC), proposal(GENERIC, scope=PULL)]
        agent = ResearchAgent(self.model, self.source, self.files, planner=self.planner)
        result = await agent.research(self.ctx, make_goal())
        self.assertEqual(result.proposed_scope.setup_network_hosts, ("docker.m.daocloud.io",))
        self.assertEqual(result.environment_spec.base_image, "docker.m.daocloud.io/library/" + GENERIC)
        self.assertIn("docker.m.daocloud.io", result.warnings[0])
        self.assertEqual([call.args[:2] for call in self.docker.run.await_args_list], [("image", "ls")])

    async def test_pypi_approval_survives_registry_cache_hit_and_offline_vetoes_both(self):
        inv = Inventory((Image(GENERIC, "3.11.8"),), ())
        hosts = ("pypi.org", "files.pythonhosted.org")
        env = ENV.model_copy(update={"dependencies": ("package==2",)})
        scope = OFFLINE.model_copy(update={"setup_network_hosts": hosts})
        both = scope.model_copy(update={"setup_network_hosts": ("docker.io", *hosts)})
        self.assertIsNone(inv.check(env, scope))
        self.assertIsNone(Inventory((), ()).check(env, both))
        self.assertTrue(Inventory((), ()).check(env, scope))
        self.assertTrue(inv.check(env, scope, offline=True))
        self.assertTrue(inv.check(ENV, scope))
        for invalid in (hosts[:1], hosts[1:], (*hosts, "other.org"), (*hosts, hosts[0])):
            self.assertTrue(inv.check(env, scope.model_copy(update={"setup_network_hosts": invalid})))
        self.planner.inventory = AsyncMock(return_value=inv)
        self.model.run.side_effect = [QUERY, proposal(GENERIC, env.dependencies, both)]
        agent = ResearchAgent(self.model, self.source, self.files, planner=self.planner)
        result = await agent.research(self.ctx, make_goal())
        self.assertEqual(result.proposed_scope.setup_network_hosts, ("pypi.tuna.tsinghua.edu.cn",))
        self.assertIsNone(inv.check(result.environment_spec, result.proposed_scope))
        self.docker.run.assert_not_called()

    async def test_runtime_and_wheel_constraints_do_not_assume_a_specific_package_layout(self):
        inv = Inventory((OLD, DEMO), ("numpy==1.26.4",))
        self.assertIsNotNone(inv.check(ENV.model_copy(update={"base_image": OLD.tag}), OFFLINE))
        wrong = ENV.model_copy(update={"base_image": DEMO.tag})
        self.assertIsNone(inv.check(wrong, OFFLINE))
        self.assertIn("Python", inv.check(wrong.model_copy(update={"python_version": "3.12"}), OFFLINE))
        self.assertIsNone(inv.check(wrong.model_copy(update={"dependencies": ("numpy<2",)}), OFFLINE))
        self.assertIn("wheel", inv.check(wrong.model_copy(update={"dependencies": ("numpy>=2",)}), OFFLINE))
        self.assertTrue(inv.check(ENV, ExecutionScope(setup_network_hosts=("example.org",))))
        self.assertIsNone(inv.check(ENV, PULL))
        self.assertTrue(inv.check(ENV, PULL, offline=True))
        self.assertTrue(inv.check(ENV, PULL, python="3.12"))

    async def test_feedback_replans_when_the_previous_image_disappears(self):
        self.planner.inventory = AsyncMock(return_value=Inventory((DEMO,), ()))
        goal = make_goal()
        previous = make_plan(goal, environment_spec=ENV, execution_scope=OFFLINE)
        context = replace(self.ctx, previous_plan=previous, remaining_searches=1,
                          research_feedback="Please check the environment again.")
        self.model.run.side_effect = [QUERY, AgentTurn('{"sufficient":true}'), proposal(DEMO.tag)]
        agent = ResearchAgent(self.model, self.source, self.files, planner=self.planner)
        result = await agent.research(context, goal)
        self.assertEqual(result.environment_spec.base_image, DEMO.tag)
        self.assertIn("preflight_error", self.model.run.await_args.args[0])
        self.source.search.assert_awaited_once()
        with self.assertRaisesRegex(RunnerError, "原方案未通过环境预检"):
            await agent.assess_plan(context, goal, previous, "")
        self.assertEqual(self.model.run.await_count, 3)

    async def test_pull_permission_remains_valid_after_cache_fill_but_new_plan_is_offline(self):
        self.planner.inventory = AsyncMock(return_value=Inventory((Image(GENERIC, "3.11.18"),), ()))
        goal = make_goal()
        previous = make_plan(goal, environment_spec=ENV, execution_scope=PULL)
        self.model.run.side_effect = [AgentTurn('{"accepted":["a"]}'), QUERY, proposal(GENERIC, scope=PULL)]
        agent = ResearchAgent(self.model, self.source, self.files, planner=self.planner)
        assessment = await agent.assess_plan(self.ctx, goal, previous, "")
        self.assertEqual(assessment.accepted, ["a"])
        result = await agent.research(self.ctx, goal)
        self.assertEqual(result.proposed_scope, OFFLINE)
        self.assertEqual(previous.execution_scope, PULL)

    async def test_docker_failure_does_not_send_daemon_details_or_create_plan(self):
        self.model.run.side_effect = [QUERY]
        self.docker.run.side_effect = SandboxError("private path")
        agent = ResearchAgent(self.model, self.source, self.files, planner=self.planner)
        with self.assertRaises(RunnerError) as caught:
            await agent.research(self.ctx, make_goal())
        self.assertNotIn("private", str(caught.exception))
        self.model.run.assert_awaited_once()

    async def test_inventory_filters_unrelated_tags_and_secrets_and_cleans_up_timed_out_probe(self):
        with TemporaryDirectory() as directory:
            wheel = Path(directory) / "sample_pkg-1.1-py3-none-any.whl"
            wheel.touch()
            planner = EnvironmentPlanner(self.docker, self.host, wheel.parent)
            self.docker.run.side_effect = [
                ProcessResult(0, b"unrelated:private\npython:3.11\nreproagent-demo-local:test\npython:3.12\n", b"", False),
                ProcessResult(0, b'["3.11.8", ["packaging==24.2"], "/usr/bin/python3"]', b"", False),
                TimeoutError(), ProcessResult(0, b"", b"", False),
            ]
            self.docker.json.return_value = dict(Os="linux", Id="sha256:"+"f"*64,
                                                 Config=dict(Env=["TOKEN=private", "PYTHON_VERSION=3.11.8"]))
            inv = await planner.inventory()
            self.assertEqual(inv, Inventory((Image("python:3.11", "3.11.8", installed=("packaging==24.2",)),), ("sample-pkg==1.1",)))
            self.assertEqual(self.docker.json.await_count, 2)
            probe, cleanup = self.docker.run.await_args_list[-2:]
            for flag in ("--pull=never", "--network=none", "--read-only", "--cap-drop=ALL", "--user=10001:10001"):
                self.assertIn(flag, probe.args)
            self.assertEqual(cleanup.args, ("rm", "-f", probe.args[3]))

    async def test_custom_prefix_or_label_cannot_authorize_special_images(self):
        self.docker.run.return_value = ProcessResult(0, b"other:lab\nregistry.local:5000/dev/python:fast\n", b"", False)
        with patch.dict(os.environ, {"REPROAGENT_IMAGE_PREFIXES": "registry.local:5000/dev/"}):
            inventory = await self.planner.inventory()
        self.assertEqual(inventory.images, ())
        self.docker.json.assert_not_called()
        self.assertIn("reference=python:*", self.docker.run.await_args.args)
        self.assertTrue(inventory.check(ENV.model_copy(update={"base_image": "other:lab"}), OFFLINE))

    async def test_domestic_image_is_limited_to_library_python_and_reviewed_host(self):
        registry = "docker.m.daocloud.io"
        tag = f"{registry}/library/{GENERIC}"
        review = PULL.model_copy(update={"setup_network_hosts": (registry,)})
        env = ENV.model_copy(update={"base_image": tag})
        empty = Inventory((), ())
        self.assertIsNone(empty.check(env, review))
        self.assertTrue(empty.check(env, PULL))
        self.assertTrue(empty.check(env, review, offline=True))
        self.assertTrue(empty.check(env.model_copy(update={"base_image": tag.replace("library", "custom")}), review))
        digest = "sha256:" + "c" * 64
        self.docker.run.side_effect = [
            ProcessResult(1, b"", b"", False), ProcessResult(0, b"", b"", False),
            ProcessResult(0, json.dumps(dict(Os="linux", Config={}, Id=digest)).encode(), b"", False),
        ]
        async with DockerSandboxProvider() as sandbox:
            sandbox._docker = self.docker
            self.assertEqual(await sandbox._image(env, review), digest)
            self.assertEqual(self.docker.run.await_args_list[1].args, ("pull", tag))

    async def test_pull_is_still_gated_by_confirmed_scope_and_uses_digest(self):
        digest = "sha256:" + "b"*64
        self.docker.run.side_effect = [
            ProcessResult(1, b"", b"", False), ProcessResult(1, b"", b"", False),
            ProcessResult(0, b"", b"", False),
            ProcessResult(0, json.dumps(dict(Os="linux", Config={}, Id=digest)).encode(), b"", False),
        ]
        async with DockerSandboxProvider() as sandbox:
            sandbox._docker = self.docker
            with self.assertRaisesRegex(SandboxError, "not authorized"):
                await sandbox._image(ENV, OFFLINE)
            self.assertEqual(self.docker.run.await_count, 1)
            self.assertEqual(await sandbox._image(ENV, PULL), digest)
            self.assertEqual(self.docker.run.await_args_list[2].args, ("pull", GENERIC))
