"""Cache inputs and archives must be verified before reuse."""

from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock

from reproagent.domain.ports import CommandOutput
from reproagent.infrastructure.sandbox.docker_client import ProcessResult
from reproagent.infrastructure.sandbox.wheel_cache import WheelCache, wheel_fingerprint


class WheelCacheTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.wheels = root / "wheels"
        self.wheels.mkdir()
        self.wheel = self.wheels / "fixture.whl"
        self.wheel.write_bytes(b"wheel")
        self.directory = root / "cache"
        self.cache = WheelCache(self.directory, wheel_fingerprint(self.wheels))
        self.inputs = ("sha256:image", "3.12", ("fixture==1",))
        self.key = self.cache.key(*self.inputs)

    def test_image_interpreter_requirements_and_wheel_contents_invalidate(self):
        for inputs in (
            ("sha256:other", "3.12", ("fixture==1",)),
            ("sha256:image", "3.11", ("fixture==1",)),
            ("sha256:image", "3.12", ("fixture==2",)),
        ):
            self.assertNotEqual(self.key, self.cache.key(*inputs))
        self.wheel.write_bytes(b"different wheel, same filename")
        changed = WheelCache(self.directory, wheel_fingerprint(self.wheels))
        self.assertNotEqual(self.key, changed.key(*self.inputs))

    async def test_failed_export_and_corruption_never_reach_a_container(self):
        codes = iter([1, 0])

        async def export(*args, on_output, **kwargs):
            await on_output(CommandOutput(stream="stderr", data=b"diagnostic"))
            await on_output(CommandOutput(stream="stdout", data=b"pristine"))
            return ProcessResult(next(codes), b"", b"", False)

        docker = AsyncMock()
        docker.run.side_effect = export
        with self.assertLogs(level="WARNING"):
            await self.cache.store(docker, "failed", self.key)
        self.assertEqual(list(self.directory.iterdir()), [])
        await self.cache.store(docker, "clean", self.key)
        archive, = self.directory.iterdir()
        self.assertEqual(archive.read_bytes(), b"pristine")
        archive.write_bytes(b"tampered")
        with self.assertLogs(level="WARNING"):
            self.assertFalse(await self.cache.restore(docker, "fresh", self.key))
        self.assertEqual(docker.run.await_count, 2)
        self.assertFalse(archive.exists())
