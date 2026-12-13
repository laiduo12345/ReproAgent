"""Run the resource supervisor against the API and Worker's shared database."""

import argparse
import asyncio
import logging
from os import getenv
from pathlib import Path
import signal
from tempfile import TemporaryDirectory

from reproagent.infrastructure.sandbox.docker_client import DockerClient
from reproagent.infrastructure.storage.database import migrate, resolve_database_path

from .service import ResourceSupervisor


async def _run(database: Path, once: bool) -> int:
    stopped = asyncio.Event()
    loop = asyncio.get_running_loop()
    if not once:
        for sig in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(sig, stopped.set)
    with TemporaryDirectory(prefix="reproagent-supervisor-") as directory:
        service = ResourceSupervisor(database, DockerClient(Path(directory)))
        logging.info("Resource Supervisor started using %s", database)
        if once:
            return 0 if await service.scan() else 1
        await service.serve(stopped)
    logging.info("Resource Supervisor stopped")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m reproagent.supervisor")
    parser.add_argument("--db-path", type=Path, help="override the shared SQLite database file")
    parser.add_argument("--once", action="store_true", help="perform one cleanup scan and exit")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    database = resolve_database_path(args.db_path or getenv("REPROAGENT_DB_PATH"))
    migrate(database)
    raise SystemExit(asyncio.run(_run(database, args.once)))


if __name__ == "__main__":
    main()
