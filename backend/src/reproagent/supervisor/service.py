"""Poll shared SQLite state and recover Docker resources independently of workers."""

import asyncio
import logging
from pathlib import Path
import sqlite3

from reproagent.domain.ports import SandboxError
from reproagent.infrastructure.sandbox.docker_client import DockerClient
from reproagent.infrastructure.sandbox.reclaim import find_late_creates, reconcile
from reproagent.infrastructure.storage.sandbox_control import SandboxControl


LOG = logging.getLogger(__name__)
_LIMIT = 4


class ResourceSupervisor:
    def __init__(self, database: Path, docker: DockerClient):
        self.control = SandboxControl(database)
        self.docker = docker
        self._slots = asyncio.Semaphore(_LIMIT)

    async def _process(self, sandbox_id: str) -> bool:
        async with self._slots:
            try:
                await reconcile(self.docker, self.control, sandbox_id)
            except (SandboxError, TimeoutError, sqlite3.OperationalError) as error:
                LOG.warning("Retrying sandbox %s on the next scan: %s", sandbox_id, error)
                return False
            return True

    async def _discover(self) -> bool:
        try:
            await find_late_creates(self.docker, self.control)
        except (SandboxError, TimeoutError, sqlite3.OperationalError) as error:
            LOG.warning("Could not check for late Docker creates: %s", error)
            return False
        return True

    async def scan(self) -> bool:
        discovered = await self._discover()
        try:
            due = await asyncio.to_thread(self.control.due)
        except sqlite3.OperationalError as error:
            LOG.warning("Could not read sandbox controls: %s", error)
            return False
        return all(await asyncio.gather(*(self._process(sandbox_id) for sandbox_id in due))) and discovered

    async def serve(self, stopped: asyncio.Event) -> None:
        active: dict[str, asyncio.Task] = {}
        discovery = None
        try:
            while not stopped.is_set():
                for sid, task in list(active.items()):
                    if task.done():
                        task.result()
                        del active[sid]
                if discovery is None or discovery.done():
                    if discovery is not None:
                        discovery.result()
                    discovery = asyncio.create_task(self._discover())
                try:
                    pending = await asyncio.to_thread(self.control.pending)
                except sqlite3.OperationalError as error:
                    LOG.warning("Could not read sandbox controls: %s", error)
                    pending = []
                # Keep one slot available for a new deadline even during a burst of manual stops.
                for sid, urgent in sorted(pending, key=lambda item: not item[1]):
                    if len(active) >= (_LIMIT if urgent else _LIMIT - 1):
                        break
                    if sid not in active:
                        active[sid] = asyncio.create_task(self._process(sid))
                try:
                    await asyncio.wait_for(stopped.wait(), timeout=0.5)
                except TimeoutError:
                    pass
        finally:
            if discovery is not None:
                await discovery
            await asyncio.gather(*active.values())
