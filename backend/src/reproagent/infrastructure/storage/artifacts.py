"""Publish complete local artifact files and index them in SQLite."""

import asyncio
import json
import os
import re
import shutil
import sqlite3
import stat
from collections.abc import AsyncIterable, AsyncIterator, Iterator
from contextlib import closing, contextmanager
from errno import EACCES, EAGAIN
from hashlib import sha256
from itertools import islice
from pathlib import Path
from tempfile import TemporaryDirectory
from time import time_ns
from typing import BinaryIO, Literal
from uuid import uuid4

from reproagent.domain.models import ArtifactRef, MessageAttachment, OracleFile
from reproagent.domain.ports import ArtifactFileMissing, ArtifactIntegrityError, ArtifactNotFound

from .resources import current_run
from .database import connect, resolve_database_path

_CHUNK_SIZE = 64 * 1024
_STALE_AFTER_NS = 60 * 1_000_000_000
_PART = re.compile(r"artifact-[0-9a-f]{32}\.part")
_STAGING = re.compile(r"inputs-[a-z0-9_]{8}")
_OWNER = ".owner"


def _try_lock(stream: BinaryIO) -> bool:
    try:
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as error:
        if error.errno in (EACCES, EAGAIN):
            return False
        raise
    return True


def _chunks(source: BinaryIO) -> Iterator[bytes]:
    return iter(lambda: source.read(_CHUNK_SIZE), b"")


class LocalArtifactStore:
    def __init__(self, database: str | Path | None = None) -> None:
        self._database = resolve_database_path(database)
        self._root = self._database.parent
        self._temporary_dir = self._root / "tmp"
        self._artifact_dir = self._root / "artifacts"

    @property
    def artifact_dir(self) -> Path:
        return self._artifact_dir

    async def publish(self, data: AsyncIterable[bytes], *, media_type: str) -> ArtifactRef:
        """Index an artifact only after the file has been fully written and renamed."""

        self._temporary_dir.mkdir(parents=True, exist_ok=True)
        self._artifact_dir.mkdir(parents=True, exist_ok=True)
        artifact_id = uuid4().hex
        digest = sha256()
        size = 0

        temporary_path = self._temporary_dir / f"artifact-{artifact_id}.part"
        meter = current_run.get()
        temporary = temporary_path.open("xb")
        try:
            with temporary:
                if not _try_lock(temporary):
                    raise OSError("Could not lock a new artifact temporary file.")
                async for chunk in data:
                    if meter:
                        meter.check(len(chunk))
                    temporary.write(chunk)
                    size += len(chunk)
                    if meter:
                        meter.pending += len(chunk)
                        meter.check()
                    digest.update(chunk)
                temporary.flush()
                os.fsync(temporary.fileno())
                # Keep the completed part fresh during the short close-to-rename interval.
                os.utime(temporary_path, None)

            ref = ArtifactRef(artifact_id=artifact_id, sha256=digest.hexdigest(), size_bytes=size)
            final_path = self._artifact_dir / artifact_id
            os.replace(temporary_path, final_path)
            self._commit_index(ref, final_path, media_type)
            if meter:
                meter.retained += size
            return ref
        finally:
            if meter:
                meter.pending -= size
            temporary_path.unlink(missing_ok=True)

    def reap_abandoned_temporary_files(self) -> int:
        """Remove stale, unlocked store-owned temporary data without touching live publishers."""
        try:
            root = self._temporary_dir.resolve(strict=True)
        except FileNotFoundError:
            return 0
        # A symlink or junction must not relocate the cleanup target.
        if root.parent != self._root.resolve() or root.name != "tmp":
            return 0
        cutoff = time_ns() - _STALE_AFTER_NS
        removed = 0
        for target in root.iterdir():
            part = _PART.fullmatch(target.name) is not None
            staging = _STAGING.fullmatch(target.name) is not None
            if not (part or staging):
                continue
            try:
                original = target.lstat()
                if original.st_mtime_ns >= cutoff or target.resolve().parent != root or target.is_junction():
                    continue
                if part and not stat.S_ISREG(original.st_mode):
                    continue
                if staging and not stat.S_ISDIR(original.st_mode):
                    continue
                guard = target if part else target / _OWNER
                if not stat.S_ISREG(guard.lstat().st_mode):
                    continue
                with guard.open("r+b") as stream:
                    if not _try_lock(stream) or target.lstat().st_mtime_ns >= cutoff:
                        continue
                if part:
                    target.unlink()
                else:
                    shutil.rmtree(target)
            except (FileNotFoundError, PermissionError):
                # Another process completed the publish or acquired the file first.
                continue
            removed += 1
        return removed

    def _commit_index(self, ref: ArtifactRef, path: Path, media_type: str) -> None:
        commit_attempted = False
        try:
            with closing(connect(self._database)) as db:
                db.execute("BEGIN")
                db.execute("""
                    INSERT INTO artifacts
                        (artifact_id, sha256, size_bytes, media_type, relative_path, created_at)
                    VALUES (?, ?, ?, ?, ?, ?)
                """, (
                    ref.artifact_id, ref.sha256, ref.size_bytes, media_type,
                    path.relative_to(self._root).as_posix(), time_ns() // 1_000_000,
                ))
                if meter := current_run.get():
                    db.execute("INSERT INTO run_artifacts VALUES (?,?)", (meter.run_id, ref.artifact_id))
                commit_attempted = True
                db.execute("COMMIT")
        except BaseException:
            if not commit_attempted or self._index_is_absent(ref.artifact_id):
                path.unlink(missing_ok=True)
            raise

    def _index_is_absent(self, artifact_id: str) -> bool:
        # A failed or interrupted commit can have become visible. Preserve the file if unsure.
        try:
            with closing(connect(self._database)) as db:
                return db.execute(
                    "SELECT 1 FROM artifacts WHERE artifact_id = ?", (artifact_id,)
                ).fetchone() is None
        except sqlite3.Error:
            return False

    @contextmanager
    def stage_inputs(self, inputs: tuple[OracleFile, ...]):
        """Copy and validate bounded input files before opening a write transaction."""
        self._temporary_dir.mkdir(parents=True, exist_ok=True)
        self._artifact_dir.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(dir=self._temporary_dir, prefix="inputs-") as staging:
            with (Path(staging) / _OWNER).open("xb") as owner:
                if not _try_lock(owner):
                    raise OSError("Could not lock a new artifact staging directory.")
                with self._stage_inputs_in(Path(staging), inputs) as result:
                    yield result
                os.utime(staging, None)

    @contextmanager
    def _stage_inputs_in(self, staging: Path, inputs: tuple[OracleFile, ...]):
        prepared, skipped = [], []
        for item in inputs:
            ref = item.artifact
            target = staging / uuid4().hex
            try:
                indexed, relative_path = self._lookup(ref.artifact_id)
                if indexed != ref:
                    raise ArtifactIntegrityError("Input metadata changed")
                digest = sha256()
                with self._open(ref.artifact_id, relative_path) as src, target.open("xb") as dest:
                    for chunk in _chunks(src):
                        if dest.tell() + len(chunk) > ref.size_bytes:
                            raise ArtifactIntegrityError("Input size changed")
                        digest.update(chunk)
                        dest.write(chunk)
                    if dest.tell() != ref.size_bytes or digest.hexdigest() != ref.sha256:
                        raise ArtifactIntegrityError("Input digest changed")
                    dest.flush()
                    os.fsync(dest.fileno())
            except (ArtifactNotFound, ArtifactIntegrityError, PermissionError):
                skipped.append(item.path)
                continue
            prepared.append((target, MessageAttachment(artifact_id=target.name, filename=item.path,
                                                       sha256=ref.sha256, size_bytes=ref.size_bytes)))
        try:
            yield prepared, skipped
        except BaseException:
            # An interrupted commit may already have made the new references visible.
            for target, item in prepared:
                if not target.exists() and self._index_is_absent(item.artifact_id):
                    (self._artifact_dir / item.artifact_id).unlink(missing_ok=True)
            raise

    def install_inputs(self, db: sqlite3.Connection, prepared, now: int) -> tuple[MessageAttachment, ...]:
        for source, item in prepared:
            dest = self._artifact_dir / item.artifact_id
            os.replace(source, dest)
            db.execute("""
                INSERT INTO artifacts(artifact_id,sha256,size_bytes,media_type,relative_path,created_at)
                VALUES (?,?,?,'application/octet-stream',?,?)
            """, (item.artifact_id, item.sha256, item.size_bytes, dest.relative_to(self._root).as_posix(), now))
        return tuple(item for _, item in prepared)

    def availability(self, refs: dict[str, ArtifactRef]) -> dict[str, str | None]:
        """Check indexed metadata and file presence without reading large archives."""
        result: dict[str, str | None] = dict.fromkeys(refs, "missing")
        if not refs:
            return result
        with closing(connect(self._database)) as db:
            for key, digest, size, path in db.execute("""
                SELECT artifact_id, sha256, size_bytes, relative_path FROM artifacts
                WHERE artifact_id IN (SELECT value FROM json_each(?))
            """, (json.dumps(list(refs)),)):
                ref = refs[key]
                if (digest, size) != (ref.sha256, ref.size_bytes):
                    result[key] = "mismatch"
                    continue
                try:
                    with self._open(key, path) as source:
                        result[key] = None if os.fstat(source.fileno()).st_size == size else "mismatch"
                except ArtifactFileMissing:
                    result[key] = "missing"
                except (ArtifactIntegrityError, OSError):
                    result[key] = "unreadable"
        return result

    async def stat(self, artifact_id: str) -> ArtifactRef:
        ref, _ = await asyncio.to_thread(self._lookup, artifact_id)
        return ref

    async def verify_integrity(self, artifact_id: str) -> ArtifactRef:
        return await asyncio.to_thread(self._verify_integrity, artifact_id)

    def _verify_integrity(self, artifact_id: str) -> ArtifactRef:
        ref, relative_path = self._lookup(artifact_id)
        digest = sha256()
        size = 0
        with self._open(artifact_id, relative_path) as source:
            for chunk in _chunks(source):
                digest.update(chunk)
                size += len(chunk)
        if size != ref.size_bytes or digest.hexdigest() != ref.sha256:
            raise ArtifactIntegrityError(f"Artifact {artifact_id!r} does not match its index.")
        return ref

    async def iter_bytes(self, artifact_id: str) -> AsyncIterator[bytes]:
        _, relative_path = await asyncio.to_thread(self._lookup, artifact_id)
        with self._open(artifact_id, relative_path) as source:
            for chunk in _chunks(source):
                yield chunk

    async def read_slice(
        self, artifact_id: str, *, start: int, stop: int, unit: Literal["byte", "line"]
    ) -> bytes:
        if start < 0 or stop < start:
            raise ValueError("Expected 0 <= start <= stop.")
        if unit not in ("byte", "line"):
            raise ValueError("Slice unit must be 'byte' or 'line'.")
        return await asyncio.to_thread(self._read_slice, artifact_id, start, stop, unit)

    def _read_slice(
        self, artifact_id: str, start: int, stop: int, unit: Literal["byte", "line"]
    ) -> bytes:
        _, relative_path = self._lookup(artifact_id)
        with self._open(artifact_id, relative_path) as source:
            # A file cannot contain more lines than bytes.
            stop = min(stop, os.fstat(source.fileno()).st_size)
            if start >= stop:
                return b""
            if unit == "byte":
                source.seek(start)
                return source.read(stop - start)
            return b"".join(islice(source, start, stop))

    def _lookup(self, artifact_id: str) -> tuple[ArtifactRef, str]:
        with closing(connect(self._database)) as db:
            row = db.execute("""
                SELECT sha256, size_bytes, relative_path FROM artifacts WHERE artifact_id = ?
            """, (artifact_id,)).fetchone()
        if row is None:
            raise ArtifactNotFound(f"No artifact matches {artifact_id!r}.")
        digest, size, relative_path = row
        return ArtifactRef(artifact_id=artifact_id, sha256=digest, size_bytes=size), relative_path

    def _open(self, artifact_id: str, relative_path: str) -> BinaryIO:
        path = (self._root / relative_path).resolve()
        if not path.is_relative_to(self._artifact_dir.resolve()):
            raise ArtifactIntegrityError(f"Artifact {artifact_id!r} has an invalid indexed path.")
        try:
            return path.open("rb")
        except FileNotFoundError as error:
            raise ArtifactFileMissing(f"Artifact {artifact_id!r} has no stored file.") from error
        except (NotADirectoryError, IsADirectoryError) as error:
            raise ArtifactIntegrityError(f"Artifact {artifact_id!r} has no readable file.") from error
