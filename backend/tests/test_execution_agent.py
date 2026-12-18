import json
import unittest
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, call

from test_domain_contracts import make_package
from reproagent.application.agents.context import ContextBuilder
from reproagent.application.agents.execution import ExecutionAgent
from reproagent.domain.enums import RunStatus
from reproagent.domain.models import ArtifactRef, ExecutionScope, SolutionAttempt
from reproagent.domain.ports import (
    ApprovalBridge, ApprovalDecision, ApprovalRevisionRequired, ApprovalUnavailable,
    ArtifactStore, CommandOutput, CommandResult, RunContext, SandboxProvider,
)
from reproagent.infrastructure.agent.adapters import AgentBackendAdapter, AgentTurn, ModelAdapter, SandboxProposal, ToolCall
from reproagent.infrastructure.storage import LocalArtifactStore, migrate

PATCH = (
    "diff --git a/src/case.py b/src/case.py\n--- a/src/case.py\n+++ b/src/case.py\n"
    "@@ -1 +1 @@\n-pass\n+print(1)\n"
)


def decision(*tools):
    return AgentTurn(None, tuple(ToolCall(str(i), name, json.dumps(args)) for i, (name, args) in enumerate(tools)))


class ExecutionAgentTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.mock_model = AsyncMock(spec=AgentBackendAdapter)
        self.sandbox = AsyncMock(spec=SandboxProvider)
        self.store = AsyncMock(spec=ArtifactStore)
        self.ctx = RunContext(task_id="task-1", run_id="run", emit_event=AsyncMock())
        self.package = make_package()
        self.attempt = SolutionAttempt(
            attempt_id="attempt", run_id="run", sandbox_id="sandbox", candidate_id="a",
            baseline_id="base", status=RunStatus.RUNNING,
        )
        self.sandbox.list_files.return_value = ("src/case.py", "tests/check.py")
        self.sandbox.read_file.return_value = b"pass"
        self.sandbox.export_diff.return_value = PATCH.encode()
        self.sandbox.snapshot.return_value = "snapshot-1"
        self.sandbox.exec_cmd.return_value = CommandResult(
            exit_code=0, elapsed_ms=4, stdout=b"ok", stderr=b"",
        )
        self.published: list[tuple[bytes, str]] = []
        self.store.publish.side_effect = self.publish

    async def publish(self, data, *, media_type):
        body = b"".join([chunk async for chunk in data])
        self.published.append((body, media_type))
        return ArtifactRef(
            artifact_id=f"artifact-{len(self.published)}", sha256=sha256(body).hexdigest(), size_bytes=len(body),
        )

    async def test_valid_repair_returns_patch_and_snapshot(self):
        self.mock_model.run.return_value = AgentTurn(json.dumps({"patch": PATCH}))
        agent = ExecutionAgent(self.mock_model, self.sandbox, self.store, checks=(("python", "check.py"),))
        outcome = await agent.run_attempt(self.ctx, self.package, self.attempt)
        self.assertIsNone(outcome.blocker)
        self.assertEqual(outcome.attempt.status, RunStatus.FINISHED)
        self.assertEqual(outcome.attempt.snapshot_id, "snapshot-1")
        self.sandbox.apply_patch.assert_awaited_once_with("sandbox", PATCH.encode())
        self.sandbox.read_file.assert_awaited_once_with("sandbox", "src/case.py", start=0, stop=8192)
        self.assertEqual(self.published, [(PATCH.encode(), "text/x-diff")])

    async def test_scope_review_stops_before_writing_or_snapshotting(self):
        bridge = AsyncMock(spec=ApprovalBridge)
        bridge.request_approval.side_effect = ApprovalRevisionRequired()
        patch = PATCH.replace("src/case.py", "lib/case.py")
        self.mock_model.run.return_value = AgentTurn(json.dumps({"patch": patch}))
        agent = ExecutionAgent(self.mock_model, self.sandbox, self.store, approvals=bridge)
        with self.assertRaises(ApprovalRevisionRequired):
            await agent.run_attempt(self.ctx, self.package, self.attempt)
        bridge.request_approval.assert_awaited_once()
        context, request = bridge.request_approval.await_args.args
        self.assertIs(context, self.ctx)
        self.assertEqual(request.requested_scope.writable_paths, ("src", "lib/case.py"))
        self.assertEqual(request.requested_scope.setup_network_hosts, self.package.execution_scope.setup_network_hosts)
        self.assertEqual(request.artifacts[0].sha256, sha256(patch.encode()).hexdigest())
        self.sandbox.apply_patch.assert_not_awaited()
        self.sandbox.snapshot.assert_not_awaited()

    async def test_native_actions_require_separate_approvals_and_ignore_simultaneous_text(self):
        bridge = AsyncMock(spec=ApprovalBridge)
        bridge.request_approval.return_value = ApprovalDecision(approved=True)
        self.mock_model.run.side_effect = [
            AgentTurn("ignored", proposal=SandboxProposal("command", argv=("python", "check.py"))),
            AgentTurn("ignored", proposal=SandboxProposal("patch", patch=PATCH)),
        ]
        agent = ExecutionAgent(self.mock_model, self.sandbox, self.store, approvals=bridge, checks=(("python", "check.py"),))
        result = await agent.run_attempt(self.ctx, self.package, self.attempt)
        self.assertIsNone(result.blocker)
        first, second = (call.args[1] for call in bridge.request_approval.await_args_list)
        self.assertNotEqual(first.request_id, second.request_id)
        self.assertEqual(first.artifacts, ())
        self.assertEqual(second.artifacts[0].sha256, sha256(PATCH.encode()).hexdigest())
        self.assertEqual(self.sandbox.exec_cmd.await_count, 2)
        self.assertEqual(self.sandbox.exec_cmd.await_args.args, ("sandbox", ("python", "check.py")))
        self.assertIn("Sandbox check", self.mock_model.run.await_args.args[0])
        self.sandbox.apply_patch.assert_awaited_once_with("sandbox", PATCH.encode())

    async def test_denial_is_terminal_and_cannot_become_blocker_research(self):
        bridge = AsyncMock(spec=ApprovalBridge)
        bridge.request_approval.return_value = ApprovalDecision(approved=False)
        agent = ExecutionAgent(self.mock_model, self.sandbox, self.store, approvals=bridge, checks=(("python", "check.py"),))
        for action in (SandboxProposal("cmd", argv=("python", "check.py")), SandboxProposal("file", patch=PATCH)):
            self.mock_model.run.return_value = AgentTurn(json.dumps({"patch": PATCH}), proposal=action)
            with self.assertRaises(ApprovalUnavailable):
                await agent.run_attempt(self.ctx, self.package, self.attempt)
        self.sandbox.exec_cmd.assert_not_awaited()
        self.sandbox.apply_patch.assert_not_awaited()
        self.sandbox.snapshot.assert_not_awaited()

    async def test_unlisted_diagnostics_never_reach_human_approval_or_execution(self):
        bridge = AsyncMock(spec=ApprovalBridge)
        self.mock_model.run.return_value = AgentTurn(None, proposal=SandboxProposal("cmd", argv=("python", "--version")))
        agent = ExecutionAgent(self.mock_model, self.sandbox, self.store, approvals=bridge)
        self.assertIsNotNone((await agent.run_attempt(self.ctx, self.package, self.attempt)).blocker)
        bridge.request_approval.assert_not_awaited()
        self.sandbox.exec_cmd.assert_not_awaited()

    async def test_no_review_for_mixed_protected_or_malformed_patch(self):
        bridge = AsyncMock(spec=ApprovalBridge)
        agent = ExecutionAgent(self.mock_model, self.sandbox, self.store, approvals=bridge)
        first = PATCH.replace("src/case.py", "lib/case.py")
        for other in ("tests/test_case.py", "oracle/x", ".git/index", "../escape"):
            self.mock_model.run.return_value = AgentTurn(json.dumps({"patch": first + PATCH.replace("src/case.py", other)}))
            result = await agent.run_attempt(self.ctx, self.package, self.attempt)
            self.assertIsNotNone(result.blocker)
        for malformed in (first.replace("@@ -1 +1 @@", "@@ bad"), first.replace("+1 @@", "+1,2 @@"),
                          first.replace("+++ b/lib", "+++ b/tests")):
            self.mock_model.run.return_value = AgentTurn(json.dumps({"patch": malformed}))
            self.assertIsNotNone((await agent.run_attempt(self.ctx, self.package, self.attempt)).blocker)
        bridge.request_approval.assert_not_awaited()
        self.sandbox.apply_patch.assert_not_awaited()
        self.assertEqual(self.ctx.emit_event.await_args.args[0].message, "execution apply_patch denied")

    async def test_oracle_patch_is_blocked_even_if_model_requests_it(self):
        self.mock_model.run.return_value = AgentTurn(json.dumps({
            "patch": PATCH.replace("src/case.py", "tests/check.py"),
        }))
        agent = ExecutionAgent(self.mock_model, self.sandbox, self.store)
        package = make_package(execution_scope=ExecutionScope(writable_paths=(".",)))
        outcome = await agent.run_attempt(self.ctx, package, self.attempt)
        self.assertEqual(outcome.attempt.status, RunStatus.FAILED)
        self.assertIsNotNone(outcome.blocker)
        self.sandbox.apply_patch.assert_not_awaited()
        self.sandbox.snapshot.assert_not_awaited()

    async def test_long_context_retains_head_tail_and_full_artifact(self):
        output = b"head-" + b"middle" * 200 + b"-tail"
        compact = await ContextBuilder(self.store, threshold=32).retain(output)
        self.assertTrue(compact.text.startswith("head-"))
        self.assertTrue(compact.text.endswith("-tail"))
        self.assertIn("artifact_id=artifact-1", compact.text)
        self.assertEqual(self.published, [(output, "text/plain")])

    async def test_history_threshold_is_inclusive_and_measured_in_utf8_bytes(self):
        builder = ContextBuilder(self.store, threshold=16)
        history = "前" * 5
        kept = await builder.retain_prior_checks([history], latest="x")
        self.assertEqual((kept.text, kept.artifact), (history, None))
        archived = await builder.retain_prior_checks([history], latest="xy")
        self.assertEqual(archived.text, "")
        self.assertEqual(archived.artifact.sha256, sha256(history.encode()).hexdigest())

    async def test_repair_compacts_old_checks_and_preserves_frozen_objective_and_recent_failure(self):
        self.mock_model.run.return_value = AgentTurn(json.dumps({"patch": PATCH}))
        first = b"first assertion failed " + b"a" * 5000
        second = b"second assertion failed " + b"b" * 5000
        self.sandbox.exec_cmd.side_effect = [
            CommandResult(exit_code=1, elapsed_ms=1, stdout=first, stderr=b""),
            CommandResult(exit_code=2, elapsed_ms=1, stdout=second, stderr=b""),
            CommandResult(exit_code=0, elapsed_ms=1, stdout=b"ok", stderr=b""),
        ]
        agent = ExecutionAgent(self.mock_model, self.sandbox, self.store, checks=(("python", "check.py"),))
        package = make_package(budget=self.package.budget.model_copy(update={"max_iterations": 3}))
        charge = AsyncMock()
        context = replace(self.ctx, charge_iteration=charge)
        outcome = await agent.run_attempt(context, package, self.attempt)
        self.assertEqual(charge.await_args_list, [call("a", 2), call("a", 3)])
        self.assertIsNone(outcome.blocker)
        self.assertEqual(outcome.attempt.status, RunStatus.FINISHED)
        prompts = [json.loads(call.args[0].split("\n", 1)[1]) for call in self.mock_model.run.await_args_list]
        initial, retry, compacted = prompts
        self.assertEqual(initial["approved_objective"], compacted["approved_objective"])
        self.assertEqual(compacted["approved_objective"]["acceptance_assertions"], ["large ID is unchanged"])
        self.assertEqual(compacted["approved_objective"]["regression_assertions"], ["null remains null"])
        self.assertEqual(compacted["writable_paths"], ["src"])
        self.assertEqual(compacted["repair_round"], 3)
        self.assertIn(first.decode(), retry["untrusted_recent_check_output"])
        self.assertIn(second.decode(), compacted["untrusted_recent_check_output"])
        self.assertEqual(compacted["untrusted_prior_check_output"], "")
        self.assertNotIn(first.decode(), json.dumps(compacted))
        ref, = outcome.attempt.artifacts
        self.assertEqual(compacted["attempt_artifacts"], [ref.model_dump(mode="json")])
        self.assertIn(first, self.published[0][0])
        self.assertEqual(sha256(self.published[0][0]).hexdigest(), ref.sha256)

    async def test_streamed_command_output_is_published_before_preview_truncation(self):
        self.mock_model.run.return_value = AgentTurn(json.dumps({"patch": PATCH}))
        full_log = b"head" + b"x" * 10_000 + b"tail"

        async def run(*args, on_output, **kwargs):
            await on_output(CommandOutput(stream="stdout", data=full_log))
            return CommandResult(exit_code=0, elapsed_ms=1, stdout=b"preview", stderr=b"", truncated=True)

        self.sandbox.exec_cmd.side_effect = run
        with TemporaryDirectory() as temporary:
            database = Path(temporary) / "runtime.sqlite3"
            migrate(database)
            store = LocalArtifactStore(database)
            agent = ExecutionAgent(self.mock_model, self.sandbox, store, checks=(("python", "check.py"),))
            result = await agent.run_attempt(self.ctx, self.package, self.attempt)

            self.assertEqual(result.attempt.status, RunStatus.FINISHED)
            log, = result.attempt.artifacts
            for ref, expected in ((log, full_log), (result.attempt.patch, PATCH.encode())):
                self.assertEqual(await store.verify_integrity(ref.artifact_id), ref)
                self.assertEqual(
                    await store.read_slice(ref.artifact_id, start=0, stop=ref.size_bytes, unit="byte"),
                    expected,
                )

    async def test_autonomous_correction_and_submission_beyond_old_step_limits(self):
        backend = AsyncMock(spec=ModelAdapter)
        charge = AsyncMock()
        context = replace(self.ctx, charge_iteration=charge)
        package = make_package(budget=self.package.budget.model_copy(update={"max_iterations": 14}))
        bridge = AsyncMock(spec=ApprovalBridge)
        edit = {"path": "src/case.py", "old_text": "not found", "new_text": "print(1)"}
        self.sandbox.list_files.return_value = ("sample.csv", "tests/check.py", *(
            f"src/{index}.py" for index in range(10)
        ), "src/case.py")
        backend.complete.side_effect = [
            decision(("read_file", {"path": "sample.csv"}), ("read_file", {"path": "src/case.py"})),
            decision(("edit_file", edit), ("write_file", {"path": "tests/check.py", "content": "fake"})),
            *[decision(("list_files", {})) for _ in range(10)],
            decision(("edit_file", {**edit, "old_text": "pass"}), ("exec_cmd", {"argv": ["python", "-c", "pass"]})),
            decision(("finish_attempt", {"summary": "Updated output."})),
        ]
        agent = ExecutionAgent(backend, self.sandbox, self.store, approvals=bridge)
        outcome = await agent.run_attempt(context, package, self.attempt)
        self.assertIsNone(outcome.blocker)
        self.assertEqual(charge.await_args_list, [call("a", n) for n in range(2, 15)])
        first = backend.complete.await_args_list[0].args[0]
        self.assertNotIn("tests/check.py", str(first))
        self.assertIn("src/9.py", str(first))
        self.assertIn("No exact match", str(backend.complete.await_args_list[2].args[0]))
        self.assertIn("execution write_file denied", [e.args[0].message for e in context.emit_event.await_args_list])
        bridge.request_approval.assert_not_awaited()
        self.sandbox.write_file.assert_awaited_once_with("sandbox", "src/case.py", b"print(1)")
        self.sandbox.exec_cmd.assert_awaited_once()
        self.assertTrue(self.sandbox.exec_cmd.await_args.kwargs["repair"])
        self.sandbox.snapshot.assert_awaited_once_with("sandbox")

    async def test_read_only_input_failed_reproduction_second_edit_and_verified_export(self):
        backend = AsyncMock(spec=ModelAdapter)
        package = make_package(budget=self.package.budget.model_copy(update={"max_iterations": 8}))
        self.sandbox.list_files.return_value = ("sample.csv", "src/case.py")
        self.sandbox.read_file.side_effect = [b"input", b"pass", b"print(1)"]
        self.sandbox.exec_cmd.side_effect = [
            CommandResult(exit_code=1, elapsed_ms=1, stdout=b"", stderr=b"expected 2"),
            CommandResult(exit_code=0, elapsed_ms=1, stdout=b"success", stderr=b""),
        ]
        run = ("exec_cmd", {"argv": ["python", "src/case.py"]})
        backend.complete.side_effect = [
            decision(("read_file", {"path": "sample.csv"})),
            decision(("edit_file", dict(path="src/case.py", old_text="pass", new_text="print(1)")), run),
            decision(("edit_file", dict(path="src/case.py", old_text="print(1)", new_text="print(2)")), run),
            decision(("export_diff", {})),
            decision(("finish_attempt", {"summary": "Retested"})),
        ]
        agent = ExecutionAgent(backend, self.sandbox, self.store)
        result = await agent.run_attempt(self.ctx, package, self.attempt)
        self.assertIsNone(result.blocker)
        self.assertIn("expected 2", str(backend.complete.await_args_list[2].args[0]))
        self.assertIn("success", str(backend.complete.await_args_list[3].args[0]))
        self.assertEqual(self.sandbox.write_file.await_args_list, [
            call("sandbox", "src/case.py", b"print(1)"), call("sandbox", "src/case.py", b"print(2)"),
        ])
        self.assertEqual(self.sandbox.export_diff.await_count, 2)
        self.sandbox.snapshot.assert_awaited_once()

    async def test_empty_diff_and_failed_command_can_be_reported_without_snapshot(self):
        model = AsyncMock(spec=ModelAdapter)
        self.sandbox.export_diff.return_value = b""
        self.sandbox.exec_cmd.return_value = CommandResult(exit_code=1, elapsed_ms=10, stdout=b"", stderr=b"failed")
        package = make_package(budget=self.package.budget.model_copy(update={"max_iterations": 3}))
        model.complete.side_effect = [
            decision(("exec_cmd", {"argv": ["pytest"]})),
            decision(("finish_attempt", {"summary": "No changes"})),
            decision(("report_blocker", {"reason": "Missing dependency"})),
        ]
        outcome = await ExecutionAgent(model, self.sandbox, self.store).run_attempt(self.ctx, package, self.attempt)
        self.assertIn("empty_diff", model.complete.await_args.args[0][-1]["content"])
        self.assertEqual(outcome.blocker.description, "Missing dependency")
        self.assertEqual(outcome.blocker.diagnostics[0]["exit_code"], 1)
        self.assertIn(b"failed", self.published[0][0])
        self.sandbox.snapshot.assert_not_awaited()

    async def test_autonomous_budget_end_does_not_commit_or_execute_the_last_edit(self):
        model = AsyncMock(spec=ModelAdapter)
        model.complete.side_effect = [
            decision(("exec_cmd", {"argv": ["pytest"]})),
            decision(("write_file", {"path": "src/case.py", "content": "pass"})),
        ]
        outcome = await ExecutionAgent(model, self.sandbox, self.store).run_attempt(self.ctx, self.package, self.attempt)
        self.assertIsNotNone(outcome.blocker)
        self.assertEqual(model.complete.await_count, 2)
        self.sandbox.write_file.assert_not_awaited()
        self.sandbox.snapshot.assert_not_awaited()
        self.sandbox.export_diff.assert_not_awaited()

    async def test_file_tools_request_review_before_any_out_of_scope_edit(self):
        for tool, args in (
            ("edit_file", {"path": "lib/new.py", "old_text": "pass", "new_text": "print()"}),
            ("write_file", {"path": "lib/new.py", "content": "print()"}),
            ("apply_patch", {"patch": PATCH.replace("src/case.py", "lib/new.py")}),
        ):
            with self.subTest(tool=tool):
                model = AsyncMock(spec=ModelAdapter)
                bridge = AsyncMock(spec=ApprovalBridge)
                model.complete.return_value = decision((tool, args))
                agent = ExecutionAgent(model, self.sandbox, self.store, approvals=bridge)
                with self.assertRaises(ApprovalRevisionRequired):
                    await agent.run_attempt(self.ctx, self.package, self.attempt)
                request = bridge.request_approval.await_args.args[1]
                self.assertEqual(request.requested_scope.writable_paths, ("src", "lib/new.py"))
                self.assertIn(b"lib/new.py", self.published[-1][0])
                self.sandbox.read_file.assert_not_awaited()
                self.sandbox.apply_patch.assert_not_awaited()
                self.sandbox.write_file.assert_not_awaited()
                self.sandbox.snapshot.assert_not_awaited()
