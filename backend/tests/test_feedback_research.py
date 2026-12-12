import json
import unittest
from unittest.mock import AsyncMock, call

from reproagent.application.agents.research import ResearchAgent
from reproagent.domain.enums import ResearchMode
from reproagent.domain.ports import ArtifactStore, RunContext, RunnerError
from reproagent.infrastructure.agent.adapters import AgentBackendAdapter, AgentBackendError, AgentTurn
from reproagent.infrastructure.mcp.research import PublicResearch

from test_domain_contracts import make_goal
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
            reply(),
            reply(questions=["Which package version?"]),
            AgentBackendError("provider rejected the request"),
        ]
        self.assertEqual((await self.research()).stop, "not_found")
        self.assertEqual((await self.research()).stop, "needs_input")
        self.assertEqual((await self.research()).stop, "unavailable")

    async def test_unknown_candidate_is_rejected_before_io(self):
        with self.assertRaisesRegex(RunnerError, "unknown candidate"):
            await self.research(keep_ids=("missing",))
        self.source.search.assert_not_awaited()
        self.model.run.assert_not_awaited()
