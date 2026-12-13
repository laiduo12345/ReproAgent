"""Poll shared SQLite state and recover Docker resources independently of workers."""

import asyncio
import logging
from pathlib import Path
import sqlite3

from reproagent.domain.ports import SandboxError
from reproagent.infrastructure.sandbox.docker_client import DockerClient
from reproagent.infrastructure.sandbox.reclaim import reconcile
from reproagent.infrastructure.storage.sandbox_control import SandboxControl


LOG = logging.getLogger(__name__)


class ResourceSupervisor:
    def __init__(self, database: Path, docker: DockerClient):
        self.control = SandboxControl(database)
        self.docker = docker
        self._slots = asyncio.Semaphore(4)

    async def _process(self, sandbox_id: str) -> bool:
        async with self._slots:
            try:
                await reconcile(self.docker, self.control, sandbox_id)
            except (SandboxError, TimeoutError, sqlite3.OperationalError) as error:
                LOG.warning("Retrying sandbox %s on the next scan: %s", sandbox_id, error)
                return False
            return True

    async def scan(self) -> bool:
        try:
            due = await asyncio.to_thread(self.control.due)
        except sqlite3.OperationalError as error:
            LOG.warning("Could not read sandbox controls: %s", error)
            return False
        return all(await asyncio.gather(*(self._process(sandbox_id) for sandbox_id in due)))

    async def serve(self, stopped: asyncio.Event) -> None:
        while not stopped.is_set():
            success = await self.scan()
            try:
                await asyncio.wait_for(stopped.wait(), timeout=0.5 if success else 1.0)
            except TimeoutError:
                continue
