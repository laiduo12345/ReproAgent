"""Application entry points for confirming the version that a user reviewed."""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal, Protocol
from uuid import uuid4

from reproagent.domain.models import VersionRef
from reproagent.domain.ports import ClarificationResult, ConversationMessage
from reproagent.domain.state_machine import ConfirmGoal, ConfirmPlan, TaskChange, Transition


class TransitionRepository(Protocol):
    def commit_transition(
        self, task_id: str, expected_revision: int, change: TaskChange, *, at: datetime
    ) -> Transition: ...


@dataclass(frozen=True, slots=True, kw_only=True)
class ReviewContext:
    reviewed: VersionRef
    expected_revision: int


class TaskOrchestrator:
    def __init__(self, repository: TransitionRepository) -> None:
        self.repository = repository

    def confirm_goal(self, task_id: str, review: ReviewContext) -> Transition:
        return self._confirm_goal(task_id, review, channel="button")

    def confirm_goal_from_message(
        self, task_id: str, message: ConversationMessage, clarification: ClarificationResult,
        *, reviewed_goal: ReviewContext | None = None,
    ) -> Transition | None:
        """Use the review context captured with the message, before it was classified."""

        if (
            message.role != "user" or reviewed_goal is None
            or not clarification.confirms_goal or clarification.fact_updates
        ):
            return None
        return self._confirm_goal(task_id, reviewed_goal, channel="conversation")

    def confirm_plan(
        self, task_id: str, review: ReviewContext, selected_candidate_ids: tuple[str, ...]
    ) -> Transition:
        return self.repository.commit_transition(
            task_id, review.expected_revision,
            ConfirmPlan(
                reviewed=review.reviewed, selected_candidate_ids=selected_candidate_ids,
                confirmation_id=uuid4().hex,
            ),
            at=datetime.now(UTC),
        )

    def _confirm_goal(
        self, task_id: str, review: ReviewContext, *, channel: Literal["button", "conversation"]
    ) -> Transition:
        return self.repository.commit_transition(
            task_id, review.expected_revision,
            ConfirmGoal(reviewed=review.reviewed, confirmation_id=uuid4().hex, channel=channel),
            at=datetime.now(UTC),
        )
