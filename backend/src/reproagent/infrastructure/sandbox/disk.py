"""Measure Docker writable layers from the host. Container output is not trusted."""

import asyncio
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from reproagent.domain.ports import SandboxError
from reproagent.infrastructure.storage.database import connect
from reproagent.infrastructure.storage.live_budget import active_timeout
from reproagent.infrastructure.storage.resources import ResourceExceeded, current_run, retained_bytes


def staging_bytes(root: Path) -> int:
    size = 0
    for item in root.rglob("*"):
        try:
            if item.is_file() and not item.is_symlink():
                size += item.stat().st_size
        except FileNotFoundError:
            continue  # Atomic publication or cleanup raced this observation.
    return size


class DiskMonitor:
    def __init__(self, docker, root, owner, control, box):
        self.docker, self.root, self.owner, self.control = docker, root, owner, control
        self.box = box
        self.meter = current_run.get()
        self.lock = asyncio.Lock()
        self.failure = None
        self.volume = len(box.baseline) if box.preparing else 0

    def remaining(self):
        if self.meter:
            self.meter.staging = staging_bytes(self.root)
            self.meter.refresh(self.box.id)
            self.meter.layer = self.volume
            return self.meter.limit - self.meter.check()
        return self.box.spec.disk_bytes - self.volume

    def release(self):
        if self.meter:
            self.meter.layer = 0
            self.meter.staging = staging_bytes(self.root)
            self.meter.refresh()

    def _account(self, layer, reason):
        box = self.box
        staging = staging_bytes(self.root)
        if self.meter:
            self.meter.refresh(box.id)
            self.meter.layer, self.meter.staging = layer, staging
            total = self.meter.retained + layer + staging + self.meter.archive + self.meter.pending
            self.meter.peak = max(self.meter.peak, total)
            reason = reason or self.meter.stop
        else:
            total = layer + staging
            if self.owner:
                with closing(connect(self.owner.database)) as db:
                    total += retained_bytes(db, self.owner.task_id, exclude_layer=box.id)
        limit = box.spec.disk_bytes
        # Reserve a bounded headroom for writes between two samples.
        if total >= limit - min(limit // 20, 16 << 20):
            reason = reason or "TaskDiskLimit"
        if reason:
            self.failure = reason
            if self.meter:
                self.meter.stop = reason
        if self.control:
            self.control.record_disk(box.id, layer, total, reason)

    async def _inspect_layer(self):
        args = ("container", "inspect", "--size", "--format",
                "[{{.SizeRw}},{{.State.OOMKilled}}]", self.box.name)
        # containerd can lose a temporary file between readdir and lstat while
        # pip installs wheels. Require a fresh reading within the same deadline.
        async with active_timeout(8):
            try:
                return await self.docker.run(*args, timeout=8)
            except SandboxError as exc:
                detail = str(exc)
                if not all(part in detail for part in (
                    "snapshotter.Usage failed", "lstat ", "no such file or directory",
                )):
                    raise
                return await self.docker.run(*args, timeout=8)

    async def check(self):
        async with self.lock:
            if not self.failure:
                try:
                    result = await self._inspect_layer()
                    layer, oom = json.loads(result.stdout)
                    if not isinstance(layer, int) or layer < 0:
                        raise ValueError("Invalid Docker writable layer size.")
                    await asyncio.to_thread(self._account, layer + self.volume, "TaskMemoryLimit" if oom else None)
                except (SandboxError, ValueError, TypeError, OSError, sqlite3.Error):
                    self.failure = "DiskMonitorUnavailable"
                    if self.meter:
                        self.meter.stop = self.failure
            if self.failure:
                raise ResourceExceeded(self.failure)
