"""Deterministic clarification for the offline API and Worker adapters."""

import re

from reproagent.domain.enums import FactLevel
from reproagent.domain.models import GoalCardVersion, GoalFact
from reproagent.domain.state_machine import missing_goal_fields
from reproagent.domain.ports import ClarificationResult, ConversationMessage, FactUpdate, RunContext

_CONFIRMATIONS = {
    "confirm goal", "i confirm the goal", "yes, confirm the goal",
    "确认目标", "确认目标卡片", "确认目标卡片内容", "确认目标并开始研究",
    "确认目标卡片内容，请冻结目标并检索候选方案",
}
_LABELS = {
    "goal": "goal", "目标": "goal",
    "observed": "observed_behavior", "actual": "observed_behavior",
    "实际": "observed_behavior", "实际现象": "observed_behavior",
    "expected": "expected_behavior", "预期": "expected_behavior", "预期结果": "expected_behavior",
}
_LABEL = re.compile(r"(?<!\w)(goal|observed|actual|expected|目标|实际现象|实际|预期结果|预期)\s*[:：]\s*", re.I)


def incomplete_goal_hint(goal: GoalCardVersion | None) -> str:
    labels = {"observed_behavior": "实际现象", "expected_behavior": "预期结果"}
    missing = "和".join(labels[key] for key in missing_goal_fields(goal))
    return f"目标卡片还不完整，请补充{missing}后再确认。" if missing else ""


def is_confirmation(text: str) -> bool:
    return text.strip().rstrip(".。!！").casefold() in _CONFIRMATIONS


async def clarify_offline(
    context: RunContext, messages: tuple[ConversationMessage, ...], *, goal=None,
) -> ClarificationResult:
    user_messages = [message for message in messages if message.role == "user"]
    if not user_messages:
        return ClarificationResult()
    latest = user_messages[-1]
    if is_confirmation(latest.text):
        return ClarificationResult(confirms_goal=True)

    facts = {}
    for message in user_messages:
        text = message.text.strip()
        labels = list(_LABEL.finditer(text))
        if not labels and text and "observed_behavior" not in facts and goal is None:
            facts["observed_behavior"] = _fact(text, message)
        for index, match in enumerate(labels):
            end = labels[index + 1].start() if index + 1 < len(labels) else len(text)
            value = text[match.end():end].strip(" \t\r\n;；")
            if value:
                facts[_LABELS[match.group(1).casefold()]] = _fact(value, message)

    # All persisted inputs may contribute when a newer message supersedes an in-flight clarification.
    positions = {message.message_id: index for index, message in enumerate(user_messages)}
    updates = tuple(
        FactUpdate(field_path=field, fact=fact)
        for field, fact in facts.items()
        if goal is None or _newer(fact, getattr(goal, field), positions)
    )
    values = {update.field_path: update.fact.value for update in updates}
    questions = tuple(
        question for field, question in (
            ("observed_behavior", "请补充实际现象或报错信息。"),
            ("expected_behavior", "请补充预期结果。"),
        )
        if not (values.get(field) or (goal and getattr(goal, field).value))
    )
    return ClarificationResult(fact_updates=updates, questions=questions)


def _newer(fact: GoalFact, current: GoalFact, positions: dict[str, int]) -> bool:
    return current.value is None or positions[fact.source_refs[0]] > max(
        (positions.get(ref, -1) for ref in current.source_refs), default=-1,
    )


def _fact(value: str, message: ConversationMessage) -> GoalFact:
    return GoalFact(value=value, level=FactLevel.CONFIRMED, source_refs=(message.message_id,))
