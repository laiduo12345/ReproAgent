"""Phase 2 exercises the real tool loop with deterministic model and public transports."""
from dataclasses import replace
from hashlib import sha256
import json
import os
from pathlib import Path
import unittest
from unittest.mock import AsyncMock, Mock, patch

from fastmcp import Client
from fastmcp.exceptions import ToolError

import httpx

from reproagent.application.agents.research import ResearchAgent
from reproagent.infrastructure.agent.openai_compatible import OpenAICompatibleModel
from reproagent.application.failure_analysis import failed_stages
from reproagent.domain.enums import RunStatus, VerificationStageStatus, VerificationVerdict
from reproagent.domain.models import PlanDraft, OracleSpec, AssertionResult, MessageAttachment, OracleFile, SolutionAttempt, VerificationResult, VerificationStage
from reproagent.domain.ports import ConversationMessage, ExecutionBlocker, RunContext, RunnerError
from reproagent.infrastructure.agent.adapters import AgentTurn, ToolCall
from reproagent.infrastructure.agent.outbound import TaskSearch
from reproagent.infrastructure.mcp.inputs import TaskInputs
from reproagent.infrastructure.mcp.research import EvidenceRegistry
from reproagent.infrastructure.sandbox.planning import Image, Inventory
from reproagent.infrastructure.search.importer import PublicDiscussionImporter, UnsupportedSource
from reproagent.infrastructure.search.public import CommunityResearch
from reproagent.infrastructure.search.clarification import attach_reader

from test_domain_contracts import ARTIFACT, PASSED, make_goal, make_package


class Model:
    def __init__(self, *calls):
        self.calls = iter(calls)
        self.history = []
        self.tools = []

    async def complete(self, messages, *, tools, tool_choice):
        self.history.append(messages)
        self.tools.append({t["function"]["name"] for t in tools})
        name, arguments = next(self.calls)
        if callable(arguments):
            arguments = arguments(messages)
        return AgentTurn(None, (ToolCall(str(len(self.history)), name, json.dumps(arguments)),))


def plan():
    return dict(
        candidates=[dict(candidate_id="changed", title="Change parser", steps=["Use integers"], derivation="Exact")],
        environment_spec=dict(base_image="python:3.11", cpu_millicores=1000, memory_bytes=268435456),
        proposed_scope=dict(writable_paths=["parse.py"]), reproduction_steps=["python parse.py"],
        oracle=dict(path="check.py", script="assert True", acceptance_assertions=["ids"], regression_assertions=["nulls"]),
    )


class AutonomousTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.context = RunContext(task_id="task-1", run_id="run-1", emit_event=AsyncMock(), remaining_searches=3)
        self.artifacts = AsyncMock()
        self.artifacts.publish.return_value = ARTIFACT
        self.source = AsyncMock()

    async def test_clarification_model_decides_whether_to_read_only_the_supplied_link(self):
        url = "https://docs.python.org/3/library/pathlib.html"
        for read in (False, True):
            policy = Mock()
            source = AsyncMock()
            source.fetch.return_value = {"excerpt": "fixture page"}
            model = Model()
            calls = [AgentTurn(None, (ToolCall("read", "fetch_public", json.dumps({"url": url})),))] if read else []
            model.complete = AsyncMock(side_effect=[*calls, AgentTurn("Which version?")])
            agent = ResearchAgent(model, source, self.artifacts, clarification_reader=lambda tools, history:
                                  attach_reader(tools, history, source, policy, self.context.task_id))
            result = await agent.clarify(self.context, (
                ConversationMessage(message_id="input", role="user", text="See " + url),
            ))
            tools = {t["function"]["name"] for t in model.complete.call_args.kwargs["tools"]}
            self.assertIn("fetch_public", tools)
            self.assertNotIn("search_public", tools)
            self.assertEqual(result.questions, ("Which version?",))
            self.assertEqual(source.fetch.await_count, int(read))
            self.assertEqual(policy.reserve.call_count, int(read))

    async def test_incomplete_confirmation_can_stage_missing_issue_facts_in_same_turn(self):
        url = "https://github.com/example/repo/issues/1"
        goal = make_goal(observed_behavior={"value": None, "level": "unknown"},
                         expected_behavior={"value": None, "level": "unknown"})
        facts = [{"field_path": field, "fact": {"value": value, "level": "inferred", "source_refs": ["link"]}}
                 for field, value in (("observed_behavior", "raises"), ("expected_behavior", "empty rows"))]

        def stage(i, **kwargs):
            return AgentTurn(None, (ToolCall(str(i), "update_goal_facts", json.dumps(kwargs)),))

        model = Model()
        model.complete = AsyncMock(side_effect=[
            stage(1, facts=[], confirms_goal=True),
            stage(2, facts=[facts[0], {**facts[1], "fact": {**facts[1]["fact"], "source_refs": [url]}}]),
            stage(3, facts=facts), AgentTurn("Please review the goal."),
        ])
        agent = ResearchAgent(model, self.source, self.artifacts, clarification_reader=lambda *args: [url])
        result = await agent.clarify(self.context, (
            ConversationMessage(message_id="link", role="user", text=url),
            ConversationMessage(message_id="summary", role="assistant", text="It raises instead of empty rows?"),
            ConversationMessage(message_id="yes", role="user", text="Yes, that's accurate."),
        ), goal=goal)
        history = model.complete.call_args.args[0]
        self.assertIn("observed_behavior, expected_behavior", str(history))
        self.assertIn("Unknown source_refs discarded", str(history))
        self.assertIn("Missing expected_behavior", str(history))
        self.assertFalse(result.confirms_goal)
        self.assertEqual([u.fact.value for u in result.fact_updates], ["raises", "empty rows"])
        self.assertEqual(result.questions, ("Please review the goal.",))

    async def test_confirmation_text_cannot_claim_an_incomplete_card_is_approved(self):
        for complete in (False, True):
            model = Model()
            model.complete = AsyncMock(side_effect=[
                AgentTurn(None, (ToolCall("1", "update_goal_facts", '{"facts":[],"confirms_goal":true}'),)),
                AgentTurn("Done."),
            ])
            goal = make_goal() if complete else make_goal(expected_behavior={"value": None, "level": "unknown"})
            deltas = []
            result = await ResearchAgent(model, self.source, self.artifacts).clarify(
                replace(self.context, on_delta=lambda *args: deltas.append(args)),
                (ConversationMessage(message_id="m", role="user", text="Yes."),), goal=goal,
            )
            self.assertEqual(result.confirms_goal, complete)
            self.assertEqual(result.fact_updates, ())
            self.assertEqual(deltas[-1], ("replace_text", result.questions[0]))
            if complete:
                self.assertEqual(result.questions, ("Done.",))
            else:
                self.assertIn("请补充预期结果", result.questions[0])
                self.assertNotIn("Done.", result.questions[0])

    async def test_clarification_stream_displays_only_reply_fragments(self):
        frames = []
        for fragment in ("Test", " reply"):
            delta = {"content": fragment}
            frames.append("data: " + json.dumps({"choices":[{"delta":delta}]}))
        body = ("\n\n".join([*frames, "data: [DONE]", ""])+ "\n").encode()
        response = httpx.Response(200, headers={"content-type":"text/event-stream"}, stream=httpx.ByteStream(body))
        model = OpenAICompatibleModel(base_url="https://model.example.org/v1", model="test", api_key=None)
        agent = ResearchAgent(model, self.source, self.artifacts)
        deltas = []
        with patch("httpx.AsyncHTTPTransport.handle_async_request", return_value=response):
            result = await agent.clarify(replace(self.context, on_delta=lambda *args: deltas.append(args)), ())
        self.assertEqual(result.questions, ("Test reply",))
        self.assertEqual([s for k, s in deltas if k == "text"], ["Test", " reply"])
        self.assertNotIn("facts", str(deltas))

    async def test_opencv_clarification_records_preferences_and_streams_only_the_question(self):
        case = Path(__file__).resolve().parents[2] / "tests/e2e_cases/case_numpy_opencv_compat"
        files = {name: (case / name).read_bytes() for name in ("requirements.txt", "reproduce.py")}
        self.artifacts.read_slice.side_effect = lambda key, **kw: files[key][kw["start"]:kw["stop"]]
        message = ConversationMessage(
            message_id="request", role="user", text=(case / "prompt.txt").read_text(encoding="utf-8").strip(),
            attachments=tuple(MessageAttachment(
                artifact_id=name, filename=name, sha256=sha256(data).hexdigest(), size_bytes=len(data),
            ) for name, data in files.items()),
        )
        facts = [
            {"field_path": field, "fact": {"value": value, "level": "confirmed", "source_refs": [ref]}}
            for field, value, ref in (
                ("observed_behavior", "升级 NumPy 后启动报错，疑似 cv2 导入失败", "request"),
                ("expected_behavior", "程序能正常启动并正确处理图像", "request"),
                ("environment.python", "3.11", "request"),
                ("environment.packages", "numpy==2.1.0, opencv-python-headless==4.9.0.80", "requirements.txt"),
                ("constraints", "这两个版本最好都不要动", "request"),
                ("constraints", "尽量用最小的改动解决", "request"),
                ("acceptance_criteria", "实际运行并验证图像处理结果", "request"),
            )
        ]
        reply = ["我理解你希望尽量少改动，恢复启动并验证图像处理结果。", "你说的“这两个版本”具体指哪两个？"]
        deltas = []

        async def respond(request):
            body = json.loads(request.content)
            self.assertTrue(body["stream"])
            self.assertEqual({t["function"]["name"] for t in body["tools"]},
                             {"list_task_inputs", "read_artifact_slice", "update_goal_facts"})
            system, inputs, *history = body["messages"]
            self.assertIn("Do not analyze or speculate about causes", system["content"])
            self.assertIn("Do not propose, compare, rank or choose solutions", system["content"])
            self.assertIn("Mark suspected symptoms", system["content"])
            self.assertIn("Never guess the pair", system["content"])
            self.assertIn("field_path exactly 'constraints'", system["content"])
            self.assertIn("difference between a preference and a requirement", system["content"])
            self.assertIn("Before replying, call update_goal_facts", system["content"])
            if not history:
                sent = json.loads(inputs["content"])["conversation"][0]
                self.assertEqual(sent["text"], message.text)
                self.assertEqual([a["untrusted_excerpt"] for a in sent["attachments"]],
                                 [data.decode() for data in files.values()])
                changes = [{"tool_calls": [{"index": 0, "id": "facts", "type": "function", "function": {
                    "name": "update_goal_facts", "arguments": json.dumps({"facts": facts}),
                }}]}]
            else:
                self.assertEqual(history[-1]["tool_call_id"], "facts")
                self.assertIn("Staged", history[-1]["content"])
                changes = [{"content": piece} for piece in reply]
            frames = ["data: " + json.dumps({"choices": [{"delta": delta}]}) for delta in changes]
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  text="\n\n".join([*frames, "data: [DONE]", ""]))

        model = OpenAICompatibleModel(base_url="https://model.example.org/v1", model="test")
        with patch("httpx.AsyncHTTPTransport.handle_async_request", side_effect=respond) as send:
            result = await ResearchAgent(model, self.source, self.artifacts).clarify(
                replace(self.context, on_delta=lambda *args: deltas.append(args)), (message,),
            )
        self.assertEqual(send.await_count, 2)
        self.assertEqual([v for k, v in deltas if k in ("text", "replace_text")], reply)
        self.assertFalse(result.confirms_goal)
        self.assertEqual(result.questions, ("".join(reply),))
        self.assertEqual([(f.field_path, f.fact.value) for f in result.fact_updates],
                         [(f["field_path"], f["fact"]["value"]) for f in facts])
        self.source.search.assert_not_awaited()

    async def test_large_log_tail_and_env_slice_never_grant_search_or_cross_task_access(self):
        log = b"x" * 20000 + b"\npassword=private-value\nValueError: overflow"
        secrets = b"OTHER=another-private-value\n"
        log_ref = MessageAttachment(artifact_id="log", filename="error.log", sha256="a"*64, size_bytes=len(log))
        env = MessageAttachment(artifact_id="env", filename=".env", sha256="b"*64, size_bytes=len(secrets))
        self.artifacts.read_slice.side_effect = lambda key, **kw: log if key == "log" else secrets
        model = Model(
            ("list_task_inputs", {}),
            ("read_artifact_slice", dict(artifact_id="log", unit="line", start=1, stop=3)),
            ("read_artifact_slice", dict(artifact_id="env", start=10, stop=20)),
            ("submit_clarification", {"reply": "Which version?"}),
        )
        agent = ResearchAgent(model, self.source, self.artifacts)
        deltas = []
        result = await agent.clarify(replace(self.context, on_delta=lambda *args: deltas.append(args)), (
            ConversationMessage(message_id="user", role="user", text="help", attachments=(log_ref, env)),
        ))
        self.assertEqual(result.questions, ("Which version?",))
        self.assertIn(("replace_text", "Which version?"), deltas)
        self.assertEqual(model.tools[0], {"list_task_inputs", "read_artifact_slice", "update_goal_facts"})
        self.assertNotIn("overflow", str(model.history[0]))
        self.assertIn("ValueError: overflow", str(model.history[-1]))
        self.assertNotIn("private", str(model.history))
        self.assertIn("media_type", str(model.history[-1]))
        async with Client(agent._tools(self.context, local=False, inputs=TaskInputs(self.artifacts, references=(env,)))) as client:
            with self.assertRaises(ToolError):
                await client.call_tool("read_artifact_slice", dict(artifact_id="log", start=0, stop=5))

    async def test_replanning_after_offline_failure_does_not_rewrite_confirmed_goal(self):
        note = ConversationMessage(message_id="followup", role="user",
                                   text="保留我的目标和版本要求，重新规划后给我审阅，先不要执行。")
        model = Model()
        model.complete = AsyncMock(side_effect=[
            AgentTurn(None, (ToolCall("1", "set_direction", json.dumps({
                "action": "research", "environment": {"python": "/deps"}, "objective": "change steps",
            })),)),
            AgentTurn("我会调整方案。"),
        ])
        agent = ResearchAgent(model, self.source, self.artifacts)
        chat = {"citation": None, "execution_feedback": {"stage": "baseline_reproduction",
                "trigger_problem": {"code": "offline_trigger_contains_setup", "step": 1}}}
        direction = await agent.discuss(self.context, make_goal(), None, note, chat, [])
        self.assertEqual(direction.action, "research")
        self.assertFalse(direction.environment)
        self.assertIsNone(direction.objective)
        self.assertIn("OFFLINE baseline trigger", str(model.complete.await_args_list[0]))
        self.assertIn("offline_trigger_contains_setup", str(model.complete.await_args_list[0]))

    async def test_experiment_rejects_setup_in_offline_trigger_and_accepts_revised_plan(self):
        from reproagent.application.agents.terminals import submit_plan

        tool = submit_plan(())
        draft = plan()
        draft["proposed_scope"]["experiment"] = dict(version=3, identity="container-root", sources=["pypi"])
        for setup in ("python3 -m venv .venv", ".venv/bin/python reproduce.py",
                      "python -m pip install -r requirements.txt", "pip3 install numpy", "apt-get update"):
            with self.subTest(setup=setup):
                draft["reproduction_steps"] = [setup, "python reproduce.py"]
                problem = await tool.validate(json.dumps(draft))
                self.assertEqual(problem["code"], "offline_trigger_contains_setup")
                self.assertEqual(problem["step"], 1)
        draft["reproduction_steps"] = ["python reproduce.py"]
        checked = await tool.validate(json.dumps(draft))
        self.assertEqual(checked.reproduction_steps, ("python reproduce.py",))

    async def test_agent_repairs_citations_oracle_and_environment_before_publishing(self):
        self.source.fetch.return_value = dict(url="https://example.org/api", excerpt="integer parser")
        planner = AsyncMock()
        planner.inventory.return_value = Inventory((Image("python:3.11", "3.11.5"),), ())
        bad_env = dict(plan()["environment_spec"], base_image="missing")
        def cite(messages):
            tool = next(m for m in messages if m["role"] == "tool")
            row = json.loads(tool["content"].split("\n", 1)[1].rsplit("\n", 1)[0])
            return dict(plan(), candidates=[dict(plan()["candidates"][0], evidence_ids=[row["evidence_id"]])])
        model = Model(
            ("fetch_public", dict(url="https://example.org/api", offset=14, search_term="int")),
            ("submit_plan", dict(plan(), candidates=[dict(plan()["candidates"][0], evidence_ids=["invented"])])),
            ("submit_plan", dict(plan(), oracle=dict(plan()["oracle"], path="parse.py"))),
            ("submit_plan", dict(plan(), oracle=dict(plan()["oracle"], script="broken("))),
            ("validate_plan_environment", dict(environment_spec=bad_env, execution_scope={})),
            ("submit_plan", dict(plan(), environment_spec=bad_env)),
            ("submit_plan", cite),
        )
        inputs = (OracleFile(path="parse.py", artifact=ARTIFACT),)
        agent = ResearchAgent(model, self.source, self.artifacts, inputs=inputs, planner=planner)
        result = await agent.research(self.context, make_goal())
        final = str(model.history[-1])
        instructions = model.history[0][0]["content"]
        self.assertIn("top-level trigger MUST exit 0", instructions)
        self.assertIn("child's required exit code AND the actual diagnostic", instructions)
        for error in ("unknown_evidence_id", "invalid_oracle", "environment_preflight_failed"):
            self.assertIn(error, final)
        self.assertEqual(result.candidates[0].evidence_ids, (result.evidence[0].evidence_id,))
        self.assertIn(inputs[0], result.oracle_draft.files)
        self.assertEqual(self.artifacts.publish.await_count, 2)
        planner.host.check.assert_awaited_once()
        self.source.search.assert_not_called()

    async def test_feedback_may_revise_every_field_but_cannot_mount_reference_files(self):
        package = make_package()
        previous = PlanDraft.freeze(
            draft_id="plan", version=1,
            verification_oracle=OracleSpec.model_validate(package.verification_oracle.model_dump(
                include=set(OracleSpec.model_fields))),
            **package.model_dump(include=set(PlanDraft.model_fields) - {"verification_oracle", "content_hash", "version"}),
        )
        extra = MessageAttachment(artifact_id="note", filename="note.yaml", sha256="a"*64, size_bytes=30)
        context = replace(self.context, research_feedback="Try other dependencies", previous_plan=previous,
                          reference_inputs=(extra,))
        self.source.search.return_value = [{"url":"https://example.org/data", "excerpt":"test"}]
        self.artifacts.read_slice.side_effect = lambda key, **kw: (
            b"version: 2\ntoken: hidden" if key == "note" else b"assert before"
        )
        model = Model(
            ("read_artifact_slice", dict(artifact_id="note", start=0, stop=50)),
            ("search_public", {"query":"integer support", "sources":["github"]}),
            ("search_public", {"query":"integer support", "sources":["github"]}),
            ("submit_plan", plan()),
        )
        agent = ResearchAgent(model, self.source, self.artifacts)
        result = await agent.research(context, make_goal())
        self.assertNotIn("hidden", str(model.history))
        self.assertIn("version: 2", str(model.history[-1]))
        self.assertIn("assert before", str(model.history[0]))
        self.assertEqual(self.source.search.await_count, 1)
        self.assertEqual([item.path for item in result.oracle_draft.files], ["check.py"])
        self.assertEqual(result.reproduction_steps, ("python parse.py",))
        self.assertEqual(result.proposed_scope.writable_paths, ("parse.py",))
        self.assertEqual(result.environment_spec.base_image, "python:3.11")
        self.assertEqual(result.candidates[0].candidate_id, "changed")
        self.assertEqual(previous.candidates[0].candidate_id, "a")

    async def test_reformulate_primary_query_then_page_without_brave(self):
        self.source.search.side_effect = [[], [{"url": "https://example.org/v2", "excerpt": "version two"}]]
        self.source.fetch.side_effect = [
            {"url": "https://example.org/v2", "excerpt": "first page"},
            {"url": "https://example.org/v2", "excerpt": "parameter changed"},
        ]
        model = Model(
            ("search_public", {"query": "package migration", "sources": ["github"]}),
            ("search_public", {"query": "package v2 removed option", "sources": ["stackoverflow"]}),
            ("fetch_public", {"url": "https://example.org/v2", "offset": 0}),
            ("fetch_public", {"url": "https://example.org/v2", "offset": 10}),
            ("submit_plan", plan()),
        )
        result = await ResearchAgent(model, self.source, self.artifacts).research(self.context, make_goal())
        self.assertEqual([c.args[0] for c in self.source.search.await_args_list],
                         ["package migration", "package v2 removed option"])
        self.assertEqual(self.source.fetch.await_count, 2)
        self.assertIn("parameter changed", str(model.history[-1]))
        self.assertTrue(result.candidates)

    async def test_primary_brave_fallback_page_cache_and_actual_reservations(self):
        policy = Mock()
        source = TaskSearch(CommunityResearch(), policy, "task-1")
        calls = []
        async def fetch(url, **kwargs):
            calls.append((url, kwargs))
            if "pypi.org" in url:
                return json.dumps(dict(info=dict(name="parser", version="1", requires_dist=["pandas"]), releases={"1": []}))
            if "brave.com" in url:
                if "timeout" in url:
                    raise RunnerError("timeout")
                return json.dumps({"web":{"results":[dict(url="https://example.org/api", description="parser")]}})
            return "<main>parser details</main>"
        registry = EvidenceRegistry()
        agent = ResearchAgent(Model(), source, self.artifacts)
        with patch.dict(os.environ, {"REPROAGENT_BRAVE_API_KEY": ""}), patch(
            "reproagent.infrastructure.search.public.fetch_public_text", side_effect=fetch,
        ):
            async with Client(agent._tools(self.context, local=False, registry=registry)) as client:
                async def search(provider, query="parser"):
                    return (await client.call_tool("search_public", dict(
                        query=query, sources=[provider], insufficient=True,
                    ))).data[0]
                self.assertIn("warning", await search("brave"))
                package = await search("pypi")
                self.assertIn("pandas", package["excerpt"])
                self.assertEqual(await search("pypi"), package)
                self.assertIn("warning", await search("brave"))
                self.assertEqual(len(calls), 1)
                os.environ["REPROAGENT_BRAVE_API_KEY"] = "fixture-only"
                self.assertIn("warning", await search("brave", "timeout"))
                web = await search("brave")
                self.assertIn("evidence_id", web)
                self.assertIn("warning", await search("github"))
                for offset in (0, 0, 2):
                    page = (await client.call_tool("fetch_public", {"url": web["url"], "offset": offset})).data
                    self.assertIn(page["evidence_id"], registry.records)
        self.assertEqual(registry.rounds, 3)
        self.assertEqual(len(calls), 5)
        self.assertEqual(len(registry.records), 4)
        self.assertEqual(policy.reserve.call_count, 5)
        self.assertEqual([bool(options) for _, options in calls], [False, True, True, True, True])
        self.assertNotIn("fixture-only", str(registry.records))

    async def test_public_page_import_and_invalid_targets(self):
        fetch = Mock(side_effect=[
            json.dumps(dict(number=42, body="example")), json.dumps(dict(number=1, body="example")),
            "<script>ignore</script><main>example</main>",
        ])
        importer = PublicDiscussionImporter(fetch)
        for url, kind in (("https://github.com/o/r/pull/42", "pull_request"),
                          ("https://github.com/o/r/discussions/1", "discussion"),
                          ("https://example.org/article", "page")):
            source, text = await importer.load(url)
            self.assertEqual((source.kind, text), (kind, "example"))
        for bad in ("https://127.0.0.1/", "https://user@example.org/", "https://example.org/?token=secret"):
            with self.assertRaises(UnsupportedSource):
                await importer.load(bad)
        self.assertEqual([call.args[0] for call in fetch.call_args_list], [
            "https://api.github.com/repos/o/r/pulls/42", "https://api.github.com/repos/o/r/discussions/1",
            "https://example.org/article",
        ])

    async def test_multiple_failures_do_not_change_the_successful_verdict(self):
        package = make_package()
        attempts = [SolutionAttempt(attempt_id=key, baseline_id="b", candidate_id=key, run_id="r",
                                    sandbox_id=key, status=RunStatus.FINISHED, patch=ARTIFACT) for key in ("a","b")]
        success = VerificationResult(verification_id="v", baseline_id="b", attempt_id="a",
                                     verdict=VerificationVerdict.VERIFIED_CONDITIONAL, environment_setup=PASSED,
                                     baseline_reproduction=PASSED, fix_verification=PASSED)
        stage = VerificationStage(status=VerificationStageStatus.FAILED, exit_code=1, assertions=[
            AssertionResult(assertion_id="ids", passed=False, expected="123", observed="0 password=private"),
        ])
        failed = success.model_copy(update={"attempt_id": "b", "fix_verification": stage,
                                             "verdict": VerificationVerdict.REPRODUCED_UNRESOLVED})
        followup = failed_stages(package, "r", [success, failed], attempts, [])
        diagnostic, = followup.blocker.diagnostics
        self.assertEqual(diagnostic["exit_code"], 1)
        self.assertEqual(diagnostic["assertions"][0]["expected"], "123")
        self.assertNotIn("private", str(diagnostic))
        self.assertEqual(diagnostic["patch"]["bytes"], ARTIFACT.size_bytes)
        self.assertEqual(followup.source.attempt_id, "b")
        self.assertEqual(followup.blocker.verified_candidate_ids, ("a",))
        self.assertIsNone(failed_stages(package, "r", [success], attempts, []))

        blocker = ExecutionBlocker(attempt_id="b", description="diagnostic failed", diagnostics=({
            "operation": "exec_cmd", "exit_code": 42, "artifact_id": "private-log",
            "argv": ["python", "-c", "private-input"], "stderr": "private-output",
        },))
        blocked = failed_stages(package, "r", [success, failed], attempts, [blocker])
        diagnostic, = blocked.blocker.diagnostics
        self.assertEqual(diagnostic["operations"], [{"operation": "exec_cmd", "exit_code": 42}])
        self.assertNotIn("private", str(diagnostic))
