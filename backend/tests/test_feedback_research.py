import asyncio
from contextlib import asynccontextmanager
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from dataclasses import replace
import unittest
from unittest.mock import AsyncMock, call, patch

from fastapi.testclient import TestClient

from wait_clarification import settled

from reproagent.api.main import create_app
from reproagent.application.agents.research import ResearchAgent
from reproagent.domain.enums import ResearchMode
from reproagent.domain.models import GoalCardVersion, SourceEvidence
from reproagent.domain.ports import ArtifactStore, RunContext, RunnerError
from reproagent.domain.research_events import research_progress
from reproagent.infrastructure.agent.adapters import AgentBackendAdapter, AgentBackendError, AgentTurn
from reproagent.infrastructure.agent.metering import MeteredModel, MeteredSearch
from reproagent.infrastructure.agent.outbound import OutboundPolicy, TaskModel, TaskSearch
from reproagent.infrastructure.mcp.research import PublicResearch
from reproagent.infrastructure.storage import LocalArtifactStore
from reproagent.infrastructure.storage.jobs import JobRepository
from reproagent.worker.__main__ import stub_worker

from test_domain_contracts import BUDGET, make_goal
from test_task_orchestration import make_plan


INITIAL = "pandas nullable integers"
REFINED = "pandas 1.5 read_csv nullable Int64"
FINDING = {
    "url": "https://pandas.pydata.org/docs/user_guide/integer_na.html",
    "excerpt": "Nullable integers preserve missing values.",
}


def reply(**payload):
    return AgentTurn(json.dumps(payload))


class FeedbackResearchTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.model = AsyncMock(spec=AgentBackendAdapter)
        self.source = AsyncMock(spec=PublicResearch)
        self.emit = AsyncMock()
        self.agent = ResearchAgent(self.model, self.source, AsyncMock(spec=ArtifactStore))
        self.context = RunContext(task_id="task-1", run_id="feedback", emit_event=self.emit)
        self.goal = make_goal()
        self.previous = make_plan(self.goal)

    async def research(self, **overrides):
        options = {
            "feedback": "Keep the first candidate and look for pandas 1.5 support.",
            "public_query": INITIAL, "remaining_rounds": 3,
            "keep_ids": ("a",), "may_search": {INITIAL, REFINED}.__contains__,
        }
        return await self.agent.research_feedback(
            self.context, self.goal, self.previous, **(options | overrides),
        )

    async def test_worker_feedback_context_preserves_scope_and_keeps_private_text_out_of_search(self):
        context = replace(self.context, previous_plan=self.previous, remaining_searches=1,
                          research_feedback="private-note", keep_candidate_ids=("a",))
        self.model.run.side_effect = [reply(query=INITIAL), reply(sufficient=True, excluded={"a": "excluded"})]
        self.source.search.return_value = []
        result = await self.agent.research(context, self.goal)
        self.assertIn("a", [item.candidate_id for item in result.candidates])
        self.assertEqual(result.proposed_scope, self.previous.execution_scope)
        self.assertNotIn("private-note", str(self.source.search.await_args))
        self.assertIn("private-note", str(self.model.run.await_args))

    async def test_feedback_language_applies_to_new_candidates_and_exclusion_reasons(self):
        self.source.search.return_value = [FINDING]
        self.model.run.return_value = reply(sufficient=True, excluded={"b": "与当前版本不兼容"})
        feedback = "请保留第一种方案，再查一下 pandas 1.5 的兼容性。"
        result = await self.research(feedback=feedback)

        instruction, data = self.model.run.await_args.args[0].split("Input data:\n", 1)
        instruction = instruction.split("Return a single JSON object", 1)[0]
        self.assertIn("user's language", instruction)
        self.assertIn("latest substantive feedback", instruction)
        self.assertIn("reasons in excluded", instruction)
        self.assertEqual(json.loads(data)["feedback"], feedback)
        self.assertEqual(result.result.candidates, (self.previous.candidates[0],))
        self.source.search.assert_awaited_once_with(INITIAL, limit=5)

    async def test_refines_query_and_preserves_review_details(self):
        equivalent = {
            "candidate_id": "related", "title": "Nullable dtype", "steps": ["Pass dtype to read_csv"],
            "equivalent_fix": "a", "evidence_ids": ["feedback-source-2"],
        }
        compatible = {
            "candidate_id": "compat", "title": "pandas 1.5 approach", "steps": ["Apply conversion after read"],
            "prerequisites": ["pandas 1.5"], "evidence_ids": ["feedback-source-2"],
        }
        self.source.search.side_effect = [[], [FINDING]]
        self.model.run.side_effect = [
            reply(next_query=REFINED),
            reply(sufficient=True, candidates=[equivalent, compatible],
                  excluded={"a": "Attempted removal", "b": "Requires a different input format"}),
        ]

        result = await self.research()

        self.assertEqual((result.stop, result.rounds), ("complete", 2))
        self.assertEqual(self.source.search.await_args_list, [call(INITIAL, limit=5), call(REFINED, limit=5)])
        self.assertEqual([item.candidate_id for item in result.result.candidates], ["a", "compat"])
        self.assertEqual(result.result.candidates[0].evidence_ids, ("source-1", "feedback-source-2"))
        self.assertEqual(result.result.candidates[1].prerequisites, ("pandas 1.5",))
        self.assertEqual([(item.candidate_id, item.action) for item in result.changes],
                         [("a", "kept"), ("b", "excluded"), ("compat", "added")])
        self.assertEqual(result.result.proposed_scope, self.previous.execution_scope)
        self.assertEqual(result.result.oracle_draft, self.previous.verification_oracle)
        self.assertEqual(len(self.previous.candidates), 2)
        events = [entry.args[0] for entry in self.emit.await_args_list]
        self.assertEqual([event.type for event in events].count("research_round"), 2)
        self.assertTrue(all("Attempted removal" not in event.message for event in events))

    async def test_sufficient_evidence_stops_early(self):
        self.source.search.return_value = [FINDING]
        self.model.run.return_value = reply(sufficient=True, next_query=REFINED)
        result = await self.research()
        self.assertEqual((result.stop, result.rounds), ("complete", 1))
        self.source.search.assert_awaited_once_with(INITIAL, limit=5)

    async def test_empty_searches_still_give_the_model_an_ordered_query_history(self):
        self.source.search.return_value = []
        self.model.run.side_effect = [reply(next_query=REFINED), reply(candidates=[])]
        outcome = await self.research()

        self.assertEqual((outcome.stop, outcome.rounds), ("not_found", 2))
        prompts = [json.loads(entry.args[0].split("Input data:\n", 1)[1]) for entry in self.model.run.await_args_list]
        self.assertEqual([data["searched_queries"] for data in prompts], [[INITIAL], [INITIAL, REFINED]])
        for entry in self.emit.await_args_list:
            self.assertNotIn(INITIAL, entry.args[0].message)
            self.assertNotIn(REFINED, entry.args[0].message)

    async def test_degraded_search_retains_one_safe_warning_across_rounds(self):
        warning = {"warning": "private provider detail"}
        self.source.search.side_effect = [[warning], [FINDING, warning]]
        self.model.run.side_effect = [reply(next_query=REFINED), reply(sufficient=True)]
        outcome = await self.research()

        self.assertEqual(outcome.stop, "complete")
        self.assertEqual(len(outcome.result.evidence), 2)
        self.assertEqual(outcome.result.warnings, ("部分公开来源不可用",))
        self.assertFalse(outcome.result.questions)
        self.assertNotIn(warning["warning"], str(self.emit.await_args_list))

    async def test_equivalent_derivation_merges_but_different_prerequisites_stay_separate(self):
        derived = {
            "candidate_id": "other", "title": "Same fix", "steps": ["Set dtype on read"],
            "equivalent_fix": "a", "derivation": "Avoid float inference at input.",
        }
        alternative = {**derived, "candidate_id": "legacy", "prerequisites": ["pandas 1.5"]}
        self.source.search.return_value = []
        self.model.run.return_value = reply(sufficient=True, candidates=[derived, alternative])
        outcome = await self.research()

        self.assertEqual(outcome.stop, "complete")
        self.assertEqual([item.candidate_id for item in outcome.result.candidates], ["a", "b", "legacy"])
        first = outcome.result.candidates[0]
        self.assertEqual(first.evidence_ids, ("source-1",))
        self.assertEqual(first.derivation, derived["derivation"])
        self.assertIsNone(self.previous.candidates[0].derivation)

    async def test_zero_budget_blocks_search_and_model_even_with_remaining_rounds(self):
        self.source.search.return_value = []
        self.model.run.return_value = reply(sufficient=True)
        for dimension in ("max_search_rounds", "max_iterations", "max_tokens", "max_cost_usd_micros"):
            with self.subTest(dimension=dimension):
                budget = BUDGET.model_copy(update={dimension: 0})
                self.goal = make_goal(budget=budget)
                self.previous = make_plan(self.goal, budget=budget)
                outcome = await self.research()
                self.assertEqual((outcome.stop, outcome.rounds), ("budget", 0))
                self.assertEqual(outcome.result.candidates, self.previous.candidates)
                self.source.search.assert_not_awaited()
                self.model.run.assert_not_awaited()
                self.emit.assert_not_awaited()

    async def test_optional_cost_limit_and_reviewed_round_ceiling(self):
        self.goal = make_goal(budget=BUDGET.model_copy(update={"max_cost_usd_micros": None}))
        self.previous = make_plan(self.goal, budget=self.goal.budget.model_copy(update={"max_search_rounds": 1}))
        self.source.search.return_value = []
        self.model.run.return_value = reply(next_query=REFINED)
        result = await self.research()
        self.assertEqual((result.stop, result.rounds), ("budget", 1))
        self.source.search.assert_awaited_once_with(INITIAL, limit=5)
        self.model.run.assert_awaited_once()

    async def test_repeat_query_does_not_consume_another_round(self):
        self.source.search.return_value = []
        self.model.run.return_value = reply(next_query="  PANDAS   nullable integers ")
        result = await self.research()
        self.assertEqual((result.stop, result.rounds), ("needs_input", 1))
        self.source.search.assert_awaited_once()

    async def test_remaining_budget_and_query_authorization_prevent_follow_on_calls(self):
        self.source.search.return_value = []
        self.model.run.return_value = reply(next_query=REFINED)
        exhausted = await self.research(remaining_rounds=0)
        self.assertEqual((exhausted.stop, exhausted.rounds), ("budget", 0))
        self.source.search.assert_not_awaited()
        self.model.run.assert_not_awaited()

        exhausted = await self.research(remaining_rounds=1)
        self.assertEqual((exhausted.stop, exhausted.rounds), ("budget", 1))
        self.source.search.assert_awaited_once()

        self.source.search.reset_mock()
        unauthorized = await self.research(may_search={INITIAL}.__contains__)
        self.assertEqual((unauthorized.stop, unauthorized.rounds), ("approval", 1))
        self.source.search.assert_awaited_once_with(INITIAL, limit=5)

    async def test_specified_method_requires_approval_before_changing(self):
        self.goal = make_goal(research_mode=ResearchMode.SPECIFIED, specified_solution="Keep exact dtype conversion")
        self.previous = make_plan(self.goal)
        self.source.search.return_value = [FINDING]
        self.model.run.return_value = reply(needs_method_approval=True, excluded={"a": "Replace the method"})
        result = await self.research()
        self.assertEqual((result.stop, result.rounds), ("approval", 1))
        self.assertEqual(result.result.candidates, self.previous.candidates)

    async def test_model_failure_is_distinct_from_no_findings_or_missing_input(self):
        self.source.search.return_value = []
        self.model.run.side_effect = [
            reply(candidates=[]),
            reply(questions=["Which package version?"]),
            AgentBackendError("provider rejected the request"),
        ]
        outcome = await self.research()
        self.assertEqual(outcome.stop, "not_found")
        self.assertTrue(outcome.result.no_solution)
        self.assertEqual((await self.research()).stop, "needs_input")
        self.assertEqual((await self.research()).stop, "unavailable")

    async def test_excluding_every_candidate_cannot_publish_an_empty_draft(self):
        self.source.search.return_value = [FINDING]
        self.model.run.return_value = reply(sufficient=True, excluded={"a": "Incompatible", "b": "Unsupported"})
        outcome = await self.research(keep_ids=())

        self.assertEqual(outcome.stop, "not_found")
        self.assertTrue(outcome.result.no_solution)
        self.assertFalse(outcome.result.candidates)
        self.assertEqual([item.candidate_id for item in self.previous.candidates], ["a", "b"])
        self.assertNotIn("research_feedback_summary", [entry.args[0].type for entry in self.emit.await_args_list])

    async def test_malformed_assessments_cannot_signal_no_solution_or_request_input(self):
        self.source.search.return_value = []
        for payload in (
            {}, {"error": "provider failure"}, {"questions": ["   "]}, {"sufficient": "true"},
            {"sufficient": True, "excluded": {"unknown": "Missing from the previous draft"}},
        ):
            with self.subTest(payload=payload):
                self.model.run.return_value = reply(**payload)
                outcome = await self.research()
                self.assertEqual(outcome.stop, "unavailable")
                self.assertFalse(outcome.result.no_solution)
                self.assertFalse(outcome.result.questions)
                self.assertEqual(outcome.result.candidates, self.previous.candidates)

    async def test_invalid_citation_rejects_the_entire_change_before_exclusions(self):
        self.source.search.return_value = [FINDING]
        invalid = {"candidate_id": "c", "title": "Bad fix", "steps": ["Try"], "evidence_ids": ["missing"]}
        valid = {**invalid, "candidate_id": "d", "title": "Good fix", "evidence_ids": ["feedback-source-2"]}
        for sufficient, candidates in ((False, [invalid]), (True, [invalid]), (True, [valid, invalid])):
            with self.subTest(sufficient=sufficient, count=len(candidates)):
                self.model.run.return_value = reply(
                    sufficient=sufficient, candidates=candidates, excluded={"b": "Replace b"},
                )
                outcome = await self.research()
                self.assertEqual(outcome.stop, "unavailable")
                self.assertFalse(outcome.result.no_solution)
                self.assertEqual(outcome.result.candidates, self.previous.candidates)
                self.assertFalse(outcome.changes)

    async def test_unknown_candidate_is_rejected_before_io(self):
        with self.assertRaisesRegex(RunnerError, "unknown candidate"):
            await self.research(keep_ids=("missing",))
        self.source.search.assert_not_awaited()
        self.model.run.assert_not_awaited()


class SameGoalFeedbackDrill(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "tasks.db"
        self.app = create_app(self.path)
        self.client = self.enterContext(TestClient(self.app))
        self.policy = OutboundPolicy(self.path, "feedback-fixture", "固定资料补研验收", 12)
        services = self.app.state.services()
        self.app.state.services = lambda: replace(services, outbound=self.policy)

    def json_response(self, response, status=200):
        self.assertEqual(response.status_code, status, response.text)
        return response.json()

    def test_saved_feedback_rounds_and_changes_replay_under_same_goal(self):
        created = self.json_response(self.client.post("/api/tasks", json={
            "prompt": "目标：修复 pandas CSV 整数类型\n实际：整数被读成浮点\n预期：保留整数和空值",
        }, headers={"X-ReproAgent-Consent": self.policy.scope}), 201)
        task_id = created["id"]
        url = "/api/tasks/" + task_id
        created = settled(self.client, url)

        def get(suffix=""):
            return self.json_response(self.client.get(url + suffix))

        goal = GoalCardVersion.model_validate(get("/goal")).reference().model_dump()
        self.json_response(self.client.post(url + "/goal/confirm", json={
            "expected_revision": created["revision"], "reviewed": goal,
        }))

        worker = stub_worker(self.path)
        worker.jobs = JobRepository(self.path, outbound_scope=self.policy.scope)
        fixture = worker.workflow
        initial = fixture.research.research

        async def first_draft(context, approved_goal):
            result = await initial(context, approved_goal)
            first, = result.candidates
            prior = SourceEvidence(evidence_id="prior-source", source_url="https://example.org/prior-fixture",
                                   retrieved_at=approved_goal.created_at, excerpt="pandas 1.5 read_csv nullable Int64")
            return replace(result, evidence=(prior,), candidates=(first, first.model_copy(update={
                "candidate_id": "legacy-only", "title": "Legacy fixture",
            })))

        fixture.research.research = first_draft
        self.assertTrue(asyncio.run(worker.run_once()))
        old = get("/plan")
        first = old["candidates"][0]["candidate_id"]
        before_budget = get("/budget")
        before_consent = get("/consent")
        feedback = {"command_id": "same-goal-uc02", "expected_revision": get()["revision"], "goal_version": goal,
                    "draft_version": old["reference"], "feedback": "保留第一项，再找兼容 pandas 1.5 的方案",
                    "keep_candidate_ids": [first]}
        endpoint = url + "/research/feedback"
        receipt = self.json_response(self.client.post(endpoint, json=feedback))
        self.assertEqual(receipt["status"], "RESEARCHING")
        self.assertEqual(self.json_response(self.client.post(endpoint, json=feedback)), receipt)
        self.assertEqual(self.client.get(url + "/plan").status_code, 404)

        source = AsyncMock(spec=PublicResearch)
        source.search.side_effect = [[], [FINDING]]
        model = AsyncMock(spec=AgentBackendAdapter)
        model.run.side_effect = [
            AgentTurn(json.dumps({"query": INITIAL}), total_tokens=7),
            AgentTurn(json.dumps({"next_query": REFINED}), total_tokens=11),
            AgentTurn(json.dumps({"sufficient": True, "candidates": [{
                "candidate_id": "compat", "title": "pandas 1.5 approach", "steps": ["Use nullable Int64"],
                "prerequisites": ["pandas 1.5"], "evidence_ids": ["feedback-source-2"],
            }], "excluded": {"legacy-only": "private-fixture-reason"}}), total_tokens=17),
        ]

        @asynccontextmanager
        async def metered_workflow(job):
            fixture.research = ResearchAgent(
                MeteredModel(TaskModel(model, self.policy, task_id), job),
                MeteredSearch(TaskSearch(source, self.policy, task_id), job), LocalArtifactStore(self.path),
            )
            yield fixture

        worker.workflow = metered_workflow
        with patch.dict(os.environ, {"REPROAGENT_MODEL_USD_MICROS_PER_1K_TOKENS": ""}):
            self.assertTrue(asyncio.run(worker.run_once()))
        source.search.assert_has_awaits([call(INITIAL, limit=5), call(REFINED, limit=5)])
        self.assertEqual(source.search.await_count, 2)
        self.assertEqual(model.run.await_count, 3)
        self.assertFalse(asyncio.run(worker.run_once()))

        event_path = url + "/events"
        full = self.client.get(event_path)
        history = self.json_response(full)["items"]
        events = [event for event in history if event["type"] == "research.progress"
                  and event["payload"]["job_id"] == receipt["job_id"]]
        progress = [event["payload"] for event in events]
        self.assertNotIn("private-fixture-reason", full.text)
        incremental = self.json_response(self.client.get(event_path, params={"cursor": events[-4]["event_id"]}))
        self.assertEqual(incremental["items"][:3], events[-3:])
        self.assertEqual([item["kind"] for item in progress],
                         ["round", "tool", "round", "tool", "source"] + ["feedback_summary"] * 4)
        self.assertEqual([item["summary"] for item in progress if item["kind"] == "round"],
                         ["补充检索第 1 轮", "补充检索第 2 轮"])
        self.assertEqual([item["summary"] for item in progress[-4:]], [
            "补研方案：新增 1，保留 1，排除 1", "补研依据：旧稿第 1 项按用户要求保留",
            "补研依据：旧稿第 2 项按补充条件排除", "补研依据：新版第 2 项由公开证据支持",
        ])
        self.assertIsNone(research_progress("research_round", "补充检索第 1 轮：样例内部详情", receipt["job_id"]))
        self.assertIsNone(research_progress("research_feedback_summary", "样例内部说明", receipt["job_id"]))

        after_budget = get("/budget")
        self.assertEqual(after_budget["used"]["search_rounds"] - before_budget["used"]["search_rounds"], 2)
        self.assertEqual(after_budget["used"]["tokens"] - before_budget["used"]["tokens"], 35)
        self.assertEqual(len(after_budget["charges"]) - len(before_budget["charges"]), 5)
        added = after_budget["charges"][len(before_budget["charges"]):]
        self.assertEqual(len({c["operation_id"] for c in added}), 5)
        self.assertEqual(len({c["reservation_id"] for c in added}), 5)
        self.assertTrue(all(c["status"] == "settled" and c["run_id"] is None for c in added))
        self.assertCountEqual([c["category"] for c in added], ["model", "model", "model", "search", "search"])
        self.assertEqual(get("/consent")["used"] - before_consent["used"], 7)
        self.assertEqual(get("/consent")["scope"], before_consent["scope"])

        current = get("/plan")
        self.assertEqual(current["goal_version"], goal)
        self.assertGreater(current["reference"]["version"], old["reference"]["version"])
        self.assertEqual(current["execution_scope"], old["execution_scope"])
        self.assertEqual(current["verification_oracle"], old["verification_oracle"])
        self.assertEqual([item["candidate_id"] for item in current["candidates"]], [first, "compat"])
        self.assertIn(FINDING["url"], [item["source_url"] for item in current["source_evidence"]])
        history = get("/research/versions")
        self.assertEqual([row["confirmable"] for row in history["drafts"]], [True, False])
        self.assertEqual(history["drafts"][1]["draft"], old)
        self.assertEqual(get("/runs"), [])
        self.assertEqual(self.json_response(self.client.post(endpoint, json=feedback)), receipt)
        self.assertEqual(get("/budget"), after_budget)

        confirm = {"expected_revision": get()["revision"], "selected_candidate_ids": ["compat"]}
        stale = self.client.post(url + "/plan/confirm", json={**confirm, "reviewed": old["reference"]})
        self.assertEqual(stale.status_code, 409, stale.text)
        self.assertEqual(get("/runs"), [])
        final = self.json_response(self.client.post(url + "/plan/confirm", json={
            **confirm, "reviewed": current["reference"],
        }))["task"]
        package, = get("/research/versions")["packages"]
        self.assertEqual(package["package"]["selected_candidate_ids"], ["compat"])
        self.assertEqual(package["run_ids"], [final["latest_run_id"]])
        print("UC-02: two search rounds, 28 fixture Tokens, one added/kept/excluded, old draft rejected.", flush=True)
