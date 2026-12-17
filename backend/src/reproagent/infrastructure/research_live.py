"""One bounded, ephemeral single-writer snapshot per research lease."""
from contextlib import closing, contextmanager, suppress
from contextvars import ContextVar
import hashlib
import json
from multiprocessing.shared_memory import SharedMemory
import os
from pathlib import Path
import sys
import threading

from .storage.database import connect

current = ContextVar("research_live", default=None)
_SIZE = 196608


def _name(path, job, worker):
    return "ra_" + hashlib.sha256(f"{path.resolve()}:{job}:{worker}".encode()).hexdigest()[:40]


@contextmanager
def publish(path, job, revision):
    if os.name != "nt" and sys.version_info < (3, 13) and not sys.platform.startswith("linux"):
        # 3.12 POSIX readers cannot opt out of unlinking the writer's shared memory.
        yield
        return
    try:
        memory = SharedMemory(name=_name(path, job.job_id, job.worker_id), create=True, size=_SIZE)
    except OSError:
        yield
        return
    snapshot = dict(job_id=job.job_id, revision=revision, text="", reasoning="", stage="", seq=0)
    lock = threading.Lock()

    def emit(kind, value):
        field = kind.removeprefix("replace_")
        if field not in {"reasoning", "text", "stage"}:
            return
        with lock:
            if not memory.buf:
                return
            snapshot[field] = (("" if kind.startswith("replace_") else snapshot[field]) + value)[-16000:]
            snapshot["seq"] += 1
            raw = json.dumps(snapshot, ensure_ascii=False).encode("utf8", errors="replace")
            if len(raw) + 36 > _SIZE:
                return
            memory.buf[:4] = bytes(4)
            memory.buf[4:36] = hashlib.sha256(raw).digest()
            memory.buf[36:36+len(raw)] = raw
            memory.buf[:4] = len(raw).to_bytes(4, "little")

    token = current.set(emit)
    try:
        yield
    finally:
        current.reset(token)
        with lock:
            memory.close()
            with suppress(FileNotFoundError):
                memory.unlink()


def read(path, task_id):
    with closing(connect(path)) as db:
        row = db.execute("""SELECT job_id,worker_id FROM jobs WHERE task_id=? AND kind='research'
                            AND status='RUNNING'""", (task_id,)).fetchone()
    if not row:
        return None
    try:
        if os.name != "nt" and sys.version_info < (3, 13):
            # Linux shared memory is backed by tmpfs. Read without registering a
            # second resource tracker (track=False was introduced in 3.13).
            with (Path("/dev/shm") / _name(path, *row)).open("rb") as shared:
                buf = shared.read(_SIZE)
            size = int.from_bytes(buf[:4], "little")
            raw = buf[36:36 + size]
            if size and hashlib.sha256(raw).digest() == buf[4:36]:
                return json.loads(raw)
            return None
        args = {} if os.name == "nt" else {"track": False}
        with closing(SharedMemory(name=_name(path, *row), **args)) as mem:
            size = int.from_bytes(mem.buf[:4], "little")
            if not size or size + 36 > _SIZE:
                return None
            digest, data = bytes(mem.buf[4:36]), bytes(mem.buf[36:36+size])
            if hashlib.sha256(data).digest() == digest:
                return json.loads(data)
    except (OSError, ValueError):
        pass
    return None
