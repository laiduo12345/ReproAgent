import asyncio
import os
import sqlite3
import subprocess
import sys
import unittest
from collections.abc import AsyncIterator
from contextlib import closing
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from textwrap import dedent
from threading import Barrier
from time import time
from unittest.mock import AsyncMock, patch

from fastmcp import Client

from reproagent.domain.ports import ArtifactIntegrityError, ArtifactNotFound
from reproagent.domain.ports import RunContext
from reproagent.infrastructure.mcp.gateway import PolicyGuard, ToolGateway
from reproagent.infrastructure.mcp.research import PublicResearch, create_research_server
from reproagent.infrastructure.storage import LocalArtifactStore, connect, migrate

_STORE_MODULE = "reproagent.infrastructure.storage.artifacts"


async def stream(*chunks: bytes) -> AsyncIterator[bytes]:
    for chunk in chunks:
        yield chunk


class ArtifactStoreTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.root = Path(self.enterContext(TemporaryDirectory())) / "var"
        self.database = self.root / "reproagent.sqlite3"
        migrate(self.database)
        self.store = LocalArtifactStore(self.database)

    def indexed_artifacts(self) -> list[tuple]:
        with closing(connect(self.database)) as db:
            return db.execute("""
                SELECT artifact_id, sha256, size_bytes, media_type, relative_path
                FROM artifacts ORDER BY artifact_id
            """).fetchall()

    def artifact_path(self, artifact_id: str) -> Path:
        return self.root / "artifacts" / artifact_id

    def assert_no_artifacts(self) -> None:
        self.assertEqual(self.indexed_artifacts(), [])
        self.assertEqual(list((self.root / "artifacts").iterdir()), [])
        self.assertEqual(list((self.root / "tmp").iterdir()), [])

    async def test_publish_indexes_only_after_atomic_rename(self) -> None:
        contents = b"a" * 80_000 + b"b" * 80_000
        expected_sha256 = sha256(contents).hexdigest()

        def check_rename(source: Path, destination: Path) -> None:
            self.assertEqual(source.parent, self.root / "tmp")
            self.assertEqual(source.read_bytes(), contents)
            self.assertEqual(self.indexed_artifacts(), [])
            real_replace(source, destination)
            self.assertEqual(self.indexed_artifacts(), [])

        real_replace = os.replace
        with patch(f"{_STORE_MODULE}.os.replace", side_effect=check_rename) as rename:
            ref = await self.store.publish(stream(contents[:80_000], contents[80_000:]), media_type="text/plain")

        rename.assert_called_once()
        self.assertEqual(self.indexed_artifacts(), [
            (ref.artifact_id, expected_sha256, len(contents), "text/plain", f"artifacts/{ref.artifact_id}"),
        ])
        self.assertEqual(ref.sha256, expected_sha256)
        self.assertEqual(ref.size_bytes, len(contents))
        self.assertEqual(await self.store.stat(ref.artifact_id), ref)
        self.assertEqual(await self.store.verify_integrity(ref.artifact_id), ref)
        chunks = [chunk async for chunk in self.store.iter_bytes(ref.artifact_id)]
        self.assertGreater(len(chunks), 1)
        self.assertEqual(b"".join(chunks), contents)
        self.assertEqual(list((self.root / "tmp").iterdir()), [])

    async def test_reaper_removes_only_stale_unlocked_artifact_data(self) -> None:
        temporary = self.root / "tmp"
        temporary.mkdir()
        stale = time() - 120
        orphan = temporary / ("artifact-" + "b" * 32 + ".part")
        orphan.write_bytes(b"unfinished")
        os.utime(orphan, (stale, stale))
        staging = temporary / "inputs-abcdefgh"
        staging.mkdir()
        (staging / ".owner").touch()
        (staging / "unfinished").write_bytes(b"staged")
        os.utime(staging, (stale, stale))
        unrelated = temporary / "reference.part"
        unrelated.touch()
        os.utime(unrelated, (stale, stale))

        async def contents():
            yield b"valid bytes"
            (active,) = [part for part in temporary.glob("artifact-*.part") if part != orphan]
            os.utime(active, (stale, stale))
            self.assertEqual(await asyncio.to_thread(self.store.reap_abandoned_temporary_files), 2)
            self.assertTrue(active.exists())
            self.assertTrue(unrelated.exists())

        artifact = await self.store.publish(contents(), media_type="text/plain")
        self.assertFalse(orphan.exists())
        self.assertFalse(staging.exists())
        self.assertEqual(await self.store.verify_integrity(artifact.artifact_id), artifact)

    async def test_reads_byte_and_line_ranges_as_original_bytes(self) -> None:
        ref = await self.store.publish(stream(b"one\r\ntwo\n\nlast"), media_type="text/plain")
        for unit, start, stop, expected in [
            ("byte", 3, 7, b"\r\ntw"),
            ("byte", 9, 5000, b"\nlast"),
            ("byte", 4, 4, b""),
            ("byte", 10**30, 10**30 + 1, b""),
            ("line", 0, 1, b"one\r\n"),
            ("line", 1, 3, b"two\n\n"),
            ("line", 2, 5000, b"\nlast"),
            ("line", 3, 4, b"last"),
            ("line", 4, 5, b""),
        ]:
            with self.subTest(unit=unit, start=start, stop=stop):
                self.assertEqual(
                    await self.store.read_slice(ref.artifact_id, start=start, stop=stop, unit=unit),
                    expected,
                )
        with self.assertRaises(ValueError):
            await self.store.read_slice(ref.artifact_id, start=-1, stop=1, unit="line")
        with self.assertRaises(ValueError):
            await self.store.read_slice(ref.artifact_id, start=2, stop=1, unit="byte")

    async def test_empty_artifact_has_a_valid_digest_and_empty_reads(self) -> None:
        ref = await self.store.publish(stream(), media_type="application/octet-stream")
        self.assertEqual(ref.size_bytes, 0)
        self.assertEqual(ref.sha256, sha256(b"").hexdigest())
        self.assertEqual(await self.store.verify_integrity(ref.artifact_id), ref)
        self.assertEqual([chunk async for chunk in self.store.iter_bytes(ref.artifact_id)], [])
        self.assertEqual(await self.store.read_slice(ref.artifact_id, start=0, stop=1, unit="line"), b"")

    async def test_unknown_and_corrupted_artifacts_are_reported(self) -> None:
        with self.assertRaises(ArtifactNotFound):
            await self.store.stat("missing")
        with self.assertRaises(ArtifactNotFound):
            await self.store.read_slice("missing", start=0, stop=1, unit="byte")

        ref = await self.store.publish(stream(b"data"), media_type="application/octet-stream")
        path = self.artifact_path(ref.artifact_id)
        path.write_bytes(b"fake")
        with self.assertRaises(ArtifactIntegrityError) as corrupted:
            await self.store.verify_integrity(ref.artifact_id)
        self.assertNotIsInstance(corrupted.exception, ArtifactNotFound)

        path.unlink()
        with self.assertRaises(ArtifactIntegrityError) as missing:
            await self.store.verify_integrity(ref.artifact_id)
        self.assertIsInstance(missing.exception, ArtifactNotFound)
        with self.assertRaises(ArtifactIntegrityError):
            await self.store.read_slice(ref.artifact_id, start=0, stop=1, unit="byte")

    async def test_stream_failure_and_cancellation_clean_temporary_files(self) -> None:
        async def broken_stream() -> AsyncIterator[bytes]:
            yield b"partial"
            raise OSError("input stopped")

        with self.assertRaisesRegex(OSError, "input stopped"):
            await self.store.publish(broken_stream(), media_type="text/plain")
        self.assert_no_artifacts()

        waiting = asyncio.Event()

        async def waiting_stream() -> AsyncIterator[bytes]:
            yield b"partial"
            waiting.set()
            await asyncio.Future()

        publish = asyncio.create_task(self.store.publish(waiting_stream(), media_type="text/plain"))
        await asyncio.wait_for(waiting.wait(), timeout=5)
        publish.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await publish
        self.assert_no_artifacts()

    async def test_rename_failure_has_no_index_or_partial_file(self) -> None:
        with patch(f"{_STORE_MODULE}.os.replace", side_effect=OSError("rename failed")):
            with self.assertRaisesRegex(OSError, "rename failed"):
                await self.store.publish(stream(b"data"), media_type="text/plain")
        self.assert_no_artifacts()

    async def test_insert_failure_removes_the_complete_unindexed_file(self) -> None:
        with closing(connect(self.database)) as db:
            db.execute("""
                CREATE TRIGGER reject_artifact BEFORE INSERT ON artifacts
                BEGIN SELECT RAISE(ABORT, 'index insert failed'); END
            """)
        with self.assertRaisesRegex(sqlite3.IntegrityError, "index insert failed"):
            await self.store.publish(stream(b"data"), media_type="text/plain")
        self.assert_no_artifacts()

    async def test_commit_error_checks_the_index_before_removing_the_file(self) -> None:
        class InterruptingCommit:
            def __init__(self, db: sqlite3.Connection, *, commit_first: bool) -> None:
                self.db = db
                self.commit_first = commit_first

            def execute(self, sql: str, parameters: tuple = ()):
                if sql == "COMMIT":
                    if self.commit_first:
                        self.db.execute(sql, parameters)
                    raise sqlite3.OperationalError("commit result unavailable")
                return self.db.execute(sql, parameters)

            def close(self) -> None:
                self.db.close()

        for commit_first in (False, True):
            with self.subTest(commit_first=commit_first):
                writer = InterruptingCommit(connect(self.database), commit_first=commit_first)
                with patch(f"{_STORE_MODULE}.connect", side_effect=[writer, connect(self.database)]):
                    with self.assertRaisesRegex(sqlite3.OperationalError, "commit result unavailable"):
                        await self.store.publish(stream(b"data"), media_type="text/plain")
                if commit_first:
                    rows = self.indexed_artifacts()
                    self.assertEqual(len(rows), 1)
                    self.assertEqual((await self.store.verify_integrity(rows[0][0])).size_bytes, 4)
                else:
                    self.assert_no_artifacts()
                self.assertEqual(list((self.root / "tmp").iterdir()), [])

    async def test_process_exit_after_rename_leaves_file_unindexed(self) -> None:
        script = dedent("""
            import asyncio
            import os
            import sys

            from reproagent.infrastructure.storage import LocalArtifactStore
            from reproagent.infrastructure.storage.artifacts import os as artifact_os

            replace = os.replace

            def replace_then_exit(source, destination):
                replace(source, destination)
                os._exit(70)

            async def data():
                yield b"complete file"

            artifact_os.replace = replace_then_exit
            asyncio.run(LocalArtifactStore(sys.argv[1]).publish(data(), media_type="text/plain"))
        """)
        result = await asyncio.to_thread(
            subprocess.run, [sys.executable, "-c", script, str(self.database)],
            capture_output=True, text=True, timeout=15,
        )
        self.assertEqual(result.returncode, 70, result.stderr)
        self.assertEqual(self.indexed_artifacts(), [])
        self.assertEqual(list((self.root / "tmp").iterdir()), [])
        artifact, = (self.root / "artifacts").iterdir()
        self.assertEqual(artifact.read_bytes(), b"complete file")
        with self.assertRaises(ArtifactNotFound):
            await self.store.stat(artifact.name)

    async def test_concurrent_publications_have_independent_files(self) -> None:
        barrier = Barrier(2)

        async def publish() -> str:
            async def gated_data() -> AsyncIterator[bytes]:
                yield b"same"
                barrier.wait(timeout=5)

            return (await self.store.publish(gated_data(), media_type="text/plain")).artifact_id

        def publish_in_thread() -> str:
            return asyncio.run(publish())

        first, second = await asyncio.gather(
            asyncio.to_thread(publish_in_thread), asyncio.to_thread(publish_in_thread),
        )
        self.assertNotEqual(first, second)
        self.assertEqual({row[0] for row in self.indexed_artifacts()}, {first, second})
        self.assertEqual(self.artifact_path(first).read_bytes(), b"same")
        self.assertEqual(self.artifact_path(second).read_bytes(), b"same")
        self.assertEqual(list((self.root / "tmp").iterdir()), [])

    async def test_research_tool_can_read_the_published_artifact(self) -> None:
        ref = await self.store.publish(stream(b"first\r\nsecond\nthird"), media_type="text/plain")
        server = create_research_server(
            AsyncMock(spec=PublicResearch), self.store, readable_artifacts=frozenset({ref.artifact_id}),
            gateway=ToolGateway(RunContext(task_id="test", run_id="test", emit_event=AsyncMock()), PolicyGuard("research")),
        )
        async with Client(server) as client:
            result = await client.call_tool("read_artifact_slice", {
                "artifact_id": ref.artifact_id, "start": 1, "stop": 2, "unit": "line",
            })
        self.assertEqual(result.data, "second\n")
