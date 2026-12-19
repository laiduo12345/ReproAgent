
"""Start a standalone SQLite worker with real or explicitly offline adapters."""

import argparse
import asyncio
import logging
from os import getenv
from pathlib import Path

from reproagent.infrastructure.agent.runtime import RuntimeConfigurationError
from reproagent.infrastructure.storage import EventRepository, LocalArtifactStore, migrate
from reproagent.infrastructure.storage.database import resolve_database_path
from reproagent.infrastructure.storage.jobs import JobRepository
from reproagent.infrastructure.storage.task_repository import TaskRepository

from .runtime import real_worker
from .service import Worker
from .stubs import FakeAgentRunner, FakeReportPublisher, FakeSandbox, FakeVerifier
from .workflow import Workflow


async def _run(worker: Worker, *, once: bool) -> None:
    if once:
        await worker.run_once()
        return
    while True:
        if not await worker.run_once():
            await asyncio.sleep(0.5)


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m reproagent.worker")
    parser.add_argument("--db-path", type=Path, help="override the SQLite database file")
    parser.add_argument("--mode", choices=("real", "stub"), default="real", help="adapter mode (default: real)")
    parser.add_argument("--once", action="store_true", help="process at most one job and exit")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    # HTTPX logs full URLs at INFO, including ephemeral CDN signatures and search queries.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    database = resolve_database_path(args.db_path if args.db_path is not None else getenv("REPROAGENT_DB_PATH"))
    try:
        worker = real_worker(database) if args.mode == "real" else stub_worker(database)
    except RuntimeConfigurationError as error:
        parser.error(str(error))
    migrate(database)
    removed = LocalArtifactStore(database).reap_abandoned_temporary_files()
    if removed:
        logging.info("Removed %d abandoned artifact temporary entries", removed)
    logging.info("Worker started in %s mode using %s", args.mode, database)
    try:
        asyncio.run(_run(worker, once=args.once))
    except KeyboardInterrupt:
        pass


def stub_worker(database: Path) -> Worker:
    artifacts = LocalArtifactStore(database)
    sandbox = FakeSandbox()
    agent = FakeAgentRunner(artifacts, sandbox)
    reports = FakeReportPublisher(artifacts)
    return Worker(
        JobRepository(database), TaskRepository(database), EventRepository(database),
        Workflow(
            research=agent, execution=agent, sandbox=sandbox, verification=FakeVerifier(sandbox),
            reports=reports, packager=reports,
        ),
    )


if __name__ == "__main__":
    main()
