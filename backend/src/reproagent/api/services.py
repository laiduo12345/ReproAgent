"""Build the API dependencies at startup, after the database is ready."""

from dataclasses import dataclass
from pathlib import Path

from reproagent.application.task_commands import TaskCommands
from reproagent.infrastructure.agent.outbound import OutboundPolicy
from reproagent.infrastructure.search.importer import PublicDiscussionImporter
from reproagent.infrastructure.storage import EventRepository, LocalArtifactStore
from reproagent.infrastructure.storage.task_queries import TaskQueries
from reproagent.infrastructure.storage.task_repository import TaskRepository


@dataclass(frozen=True, slots=True)
class ApiServices:
    tasks: TaskRepository
    queries: TaskQueries
    commands: TaskCommands
    artifacts: LocalArtifactStore
    events: EventRepository
    importer: PublicDiscussionImporter | None
    sandbox_capacity: int
    outbound: OutboundPolicy | None

    @classmethod
    def build(cls, path: Path, *, importer: PublicDiscussionImporter | None, clarify, sandbox_capacity: int,
              outbound: OutboundPolicy | None = None):
        tasks = TaskRepository(path)
        events = EventRepository(path)
        return cls(
            tasks=tasks, queries=TaskQueries(path), commands=TaskCommands(path, tasks, events, clarify),
            artifacts=LocalArtifactStore(path), events=events, importer=importer,
            sandbox_capacity=sandbox_capacity, outbound=outbound,
        )
