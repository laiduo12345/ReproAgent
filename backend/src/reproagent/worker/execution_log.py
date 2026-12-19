"""Bind each public log entry to its run-local phase or candidate attempt."""
from uuid import uuid4

from reproagent.domain.enums import ExecutionStage
from reproagent.domain.execution_events import ExecutionActivity
from reproagent.domain.ports import RunnerEvent


class ExecutionLog:
    def __init__(self):
        self.stage = None
        self.group_id = uuid4().hex
        self.attempt_id = None
        self.candidate_id = None

    def payload(self, event: RunnerEvent) -> dict:
        activity = event.activity
        if event.type in ExecutionStage or event.type == "report":
            activity = activity or ExecutionActivity(kind="stage", status="started")
            # Multiple preparation notifications can describe a single environment.
            # A return from baseline, or a new worker invocation, begins a new visit.
            if activity.attempt_id:
                self.group_id = activity.attempt_id
            elif event.type != self.stage:
                self.group_id = uuid4().hex
            self.stage = event.type
            self.attempt_id = activity.attempt_id
            self.candidate_id = activity.candidate_id
        elif activity is None:
            activity = ExecutionActivity(
                kind=event.type,
                status="completed" if event.type == "repair_snapshot" else "info",
            )
        facts = activity.model_dump(mode="json", exclude_none=True)
        facts["group_id"] = self.group_id
        if self.stage:
            facts["stage"] = self.stage
        if self.attempt_id:
            facts.update(attempt_id=self.attempt_id, candidate_id=self.candidate_id)
        return {"message": event.message, "channel": "system", "activity": facts}
