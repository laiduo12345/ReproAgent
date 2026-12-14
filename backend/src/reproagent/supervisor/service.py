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


def _batch(pending: list[tuple[str, bool]], free: int, running_regular: int) -> list[tuple[str, bool]]:
    # Preserve oldest-first order within each class. Leave a slot for deadlines
    # during manual bursts, and give waiting cancellations a turn even under load.
    urgent = [item for item in pending if item[1]]
    regular = [item for item in pending if not item[1]]
    reserve = 1 if regular and not running_regular else 0
    selected = urgent[:max(0, free - reserve)]
    regular_slots = min(free - len(selected), _LIMIT - 1 - running_regular)
    return selected + regular[:regular_slots]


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
                LOG.warning("Sandbox %s cleanup will be retried: %s", sandbox_id, error)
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
        active: dict[str, tuple[asyncio.Task[bool], bool]] = {}
        discovery = None
        try:
            while not stopped.is_set():
                # Skip one poll after failure unless the urgency has changed.
                failed = set()
                for sid, (task, urgent) in list(active.items()):
                    if task.done():
                        if not task.result():
                            failed.add((sid, urgent))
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
                ready = [item for item in pending if item[0] not in active and item not in failed]
                running_regular = sum(not urgent for _, urgent in active.values())
                for sid, urgent in _batch(ready, _LIMIT - len(active), running_regular):
                    active[sid] = (asyncio.create_task(self._process(sid)), urgent)
                try:
                    await asyncio.wait_for(stopped.wait(), timeout=0.5)
                except TimeoutError:
                    pass
        finally:
            if discovery is not None:
                await discovery
            await asyncio.gather(*(task for task, _ in active.values()))
