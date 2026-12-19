"""Task-owned disk accounting. One execution lease owns a task at a time."""

from contextlib import closing, contextmanager
from contextvars import ContextVar
from pathlib import Path
from sqlite3 import Connection

from .database import connect


class ResourceExceeded(RuntimeError):
    """Abort this run even if a provider translates a failed command into a verdict."""


def retained_bytes(db: Connection, task_id: str, *, exclude_layer: str | None = None) -> int:
    # Count references once, not once per plan/attempt pointing to a file.
    return db.execute("""
        WITH owned(id) AS (
            SELECT json_extract(f.value, '$.artifact_id')
              FROM messages m, json_each(m.attachments_json) f WHERE m.task_id=:task
            UNION
            SELECT a.artifact_id FROM run_artifacts a JOIN runs r USING(run_id) WHERE r.task_id=:task
            UNION
            SELECT f.value FROM plan_history p, json_tree(p.snapshot_json, '$.verification_oracle') f
             WHERE p.task_id=:task AND f.key='artifact_id'
            UNION
            -- Retain originals, manifests, recipes and unselected trees before any run exists.
            SELECT f.value FROM settings s, json_each(s.value_json) entry, json_tree(entry.value, '$.item') f
             WHERE s.key='public-inputs:' || :task AND f.key='artifact_id'
        )
        SELECT (SELECT coalesce(sum(size_bytes),0) FROM artifacts WHERE artifact_id IN owned)
             + (SELECT coalesce(sum(length(content)),0) FROM pending_uploads WHERE task_id=:task)
             + (SELECT coalesce(sum(length(CAST(payload_json AS BLOB))),0) FROM events WHERE task_id=:task)
             + (SELECT coalesce(sum(layer_bytes),0) FROM sandboxes
                 WHERE task_id=:task AND status <> 'DESTROYED' AND sandbox_id IS NOT :exclude)
    """, {"task": task_id, "exclude": exclude_layer}).fetchone()[0]


class RunResources:
    def __init__(self, path: Path, task_id: str, run_id: str, limit: int):
        self.path, self.task_id, self.run_id, self.limit = path, task_id, run_id, limit
        self.pending = 0
        self.archive = 0
        self.staging = 0
        self.layer = 0
        self.peak = 0
        self.stop = None
        self.disk_mode = None
        self.refresh()

    def refresh(self, exclude_layer=None):
        with closing(connect(self.path)) as db:
            self.retained = retained_bytes(db, self.task_id, exclude_layer=exclude_layer)

    def check(self, extra=0):
        total = self.retained + self.staging + self.layer + self.pending + self.archive
        self.peak = max(self.peak, total)
        if total + extra > self.limit:
            self.stop = self.stop or "TaskDiskLimit"
        if self.stop:
            raise ResourceExceeded(self.stop)
        return total

    def finish(self):
        with closing(connect(self.path)) as db:
            db.execute("""UPDATE runs SET peak_disk=max(coalesce(peak_disk,0),?), resource_stop=coalesce(resource_stop,?)
                          WHERE run_id=? AND task_id=?""", (self.peak, self.stop, self.run_id, self.task_id))


current_run: ContextVar[RunResources | None] = ContextVar("resource_limits", default=None)


@contextmanager
def measure_resources(path, task_id, run_id, limit):
    if limit is None:
        yield
        return
    meter = RunResources(path, task_id, run_id, limit)
    token = current_run.set(meter)
    try:
        meter.check()
        yield meter
        meter.refresh()
        meter.check()
    finally:
        current_run.reset(token)
        meter.finish()


@contextmanager
def stage_file(path: Path):
    """Check each block before copying task data into the sandbox staging tree."""
    meter = current_run.get()
    with path.open("xb") as output:
        if not meter:
            yield output
            return

        class Sink:
            def write(self, data):
                meter.check(len(data))
                written = output.write(data)
                meter.staging += written
                meter.check()
                return written

        try:
            yield Sink()
        except BaseException:
            meter.staging = max(0, meter.staging - output.tell())
            raise


@contextmanager
def account_archive(stream):
    """Reserve archive growth as it is written, including the overlap during publication."""
    meter = current_run.get()
    if not meter:
        yield stream
        return

    class CountedStream:
        def __getattr__(self, name):
            return getattr(stream, name)

        def write(self, data):
            size = max(meter.archive, stream.tell() + len(data))
            meter.check(size - meter.archive)
            written = stream.write(data)
            meter.archive = size
            meter.check()
            return written

    try:
        yield CountedStream()
    finally:
        meter.archive = 0
