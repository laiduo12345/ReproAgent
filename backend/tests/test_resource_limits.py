from contextlib import closing
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from reproagent.application.uploads import stage
from reproagent.application.workspace_inputs import WorkspaceLimitExceeded
from reproagent.domain.ports import SandboxError
from reproagent.infrastructure.sandbox.disk import DiskMonitor
from reproagent.infrastructure.storage import LocalArtifactStore, connect, migrate
from reproagent.infrastructure.storage.budget_defaults import freeze_task_defaults
from reproagent.infrastructure.storage.resources import (
    ResourceExceeded, account_archive, current_run, measure_resources, retained_bytes, stage_file,
)


class DiskMonitorTests(unittest.IsolatedAsyncioTestCase):
    missing = "snapshotter.Usage failed for abc: lstat /deps/a.pyc.123: no such file or directory"

    def monitor(self, *samples):
        root = Path(self.enterContext(TemporaryDirectory()))
        box = SimpleNamespace(name="test", preparing=False, spec=SimpleNamespace(disk_bytes=1024))
        docker = AsyncMock()
        docker.run.side_effect = samples
        return DiskMonitor(docker, root, None, None, box)

    async def test_disappearing_install_file_requires_fresh_sample(self):
        monitor = self.monitor(SandboxError(self.missing), SimpleNamespace(stdout=b"[12,false]"))
        await monitor.check()
        self.assertEqual(monitor.docker.run.await_count, 2)
        self.assertEqual(*monitor.docker.run.await_args_list)
        self.assertIsNone(monitor.failure)

    async def test_size_retry_never_hides_overages_or_unavailable_monitor(self):
        for sample, reason in (
            (SimpleNamespace(stdout=b"[1024,false]"), "TaskDiskLimit"),
            (SimpleNamespace(stdout=b"[12,true]"), "TaskMemoryLimit"),
            (SandboxError(self.missing), "DiskMonitorUnavailable"),
        ):
            with self.subTest(reason=reason):
                monitor = self.monitor(SandboxError(self.missing), sample)
                with self.assertRaisesRegex(ResourceExceeded, reason):
                    await monitor.check()
                self.assertEqual(monitor.docker.run.await_count, 2)

    async def test_unrelated_inspect_failure_stops_without_retry(self):
        for error in ("no such file or directory", "snapshotter.Usage failed: lstat /deps: permission denied"):
            monitor = self.monitor(SandboxError(error))
            with self.assertRaisesRegex(ResourceExceeded, "DiskMonitorUnavailable"):
                await monitor.check()
            monitor.docker.run.assert_awaited_once()


class StorageQuotaTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.path = Path(self.enterContext(TemporaryDirectory())) / "tasks.sqlite3"
        migrate(self.path)
        self.db = self.enterContext(closing(connect(self.path)))
        self.db.execute("INSERT INTO tasks (task_id,created_at,updated_at) VALUES ('a',0,0)")
        self.db.execute("INSERT INTO runs (run_id,task_id,kind,created_at,updated_at) VALUES ('r','a','execute',0,0)")
        freeze_task_defaults(self.db, "a", 0)

    async def test_partial_artifact_is_discarded_and_retained_file_is_charged_across_runs(self):
        async def chunks():
            yield b"1234"
            yield b"5678"

        store = LocalArtifactStore(self.path)
        with self.assertRaisesRegex(ResourceExceeded, "TaskDiskLimit"):
            with measure_resources(self.path, "a", "r", 13):
                await store.publish(chunks(), media_type="text/plain")
                await store.publish(chunks(), media_type="text/plain")
        self.assertIsNone(current_run.get())
        self.assertEqual(retained_bytes(self.db, "a"), 8)
        self.assertEqual(retained_bytes(self.db, "other"), 0)
        self.assertFalse(list((self.path.parent / "tmp").iterdir()))
        self.assertEqual(self.db.execute("SELECT peak_disk,resource_stop FROM runs").fetchone(), (12, "TaskDiskLimit"))
        with self.assertRaises(ResourceExceeded):
            with measure_resources(self.path, "a", "r", 7):
                self.fail("should not enter a full workspace")

    def test_dependency_copy_rejects_the_next_block_before_writing(self):
        destination = self.path.parent / "wheel.part"
        with self.assertRaises(ResourceExceeded):
            with measure_resources(self.path, "a", "r", 6), stage_file(destination) as output:
                output.write(b"1234")
                output.write(b"5678")
        self.assertEqual(destination.read_bytes(), b"1234")

    def test_archive_growth_counts_rewrites_only_once(self):
        stream = BytesIO()
        with self.assertRaises(ResourceExceeded):
            with measure_resources(self.path, "a", "r", 5), account_archive(stream) as output:
                output.write(b"12345")
                output.seek(0)
                output.write(b"abcde")
                output.write(b"f")
        self.assertEqual(stream.getvalue(), b"abcde")

    def test_staged_upload_respects_remaining_task_space(self):
        self.db.execute("""UPDATE settings SET value_json=json_set(value_json,'$.resources.disk_bytes',1048576)
                           WHERE key='budget:a'""")
        stage(self.path, "a", "small.txt", b"1234")
        with self.assertRaises(WorkspaceLimitExceeded):
            stage(self.path, "a", "too-big.bin", bytes(1 << 20))
        self.assertEqual(retained_bytes(self.db, "a"), 4)
