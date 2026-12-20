"""Host state is independent of the source tree and of the SQLite schema."""
from contextlib import contextmanager, closing
import fcntl
import json
import os
from pathlib import Path
import shutil
import sqlite3
from tempfile import NamedTemporaryFile
from uuid import uuid4

from .bundle import digest


def read(path, default=None):
    try:
        return json.loads(path.read_bytes())
    except FileNotFoundError:
        return default


def save(path, data):
    with NamedTemporaryFile(dir=path.parent, delete=False) as f:
        try:
            f.write(json.dumps(data, ensure_ascii=False).encode())
            f.flush()
            os.fsync(f.fileno())
            os.replace(f.name, path)
            fd = os.open(path.parent, os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            Path(f.name).unlink(missing_ok=True)


@contextmanager
def locked(path, wait=False):
    with path.open("a") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            raise RuntimeError("实例正在运行或正在处理其他操作。") from None
        yield f


def occupied(path):
    try:
        with locked(path):
            return False
    except RuntimeError:
        return True


def database(home, state):
    return home / "data" / state["generation"] / "tasks.sqlite3"


def release(home, state):
    return home / "releases" / state["build"]


def validate_data(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA integrity_check").fetchone() != ("ok",) or db.execute(
                "PRAGMA foreign_key_check").fetchone():
            raise RuntimeError("数据库完整性检查失败")
        for relative, expected, size in db.execute("SELECT relative_path,sha256,size_bytes FROM artifacts"):
            target = (path.parent / relative).resolve()
            if (not target.is_relative_to(path.parent / "artifacts")
                    or target.stat().st_size != size or digest(target) != expected):
                raise RuntimeError("历史工件校验失败")


def snapshot(source, target):
    """Called only while all service processes are stopped. Keep old generation untouched."""
    with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)) as db:
        with closing(sqlite3.connect(target)) as copy:
            db.backup(copy)
    artifacts = source.parent / "artifacts"
    if artifacts.is_dir():
        if artifacts.is_symlink() or any(p.is_symlink() for p in artifacts.rglob("*")):
            raise ValueError("工件目录包含非法链接")
        shutil.copytree(artifacts, target.parent / "artifacts")
    validate_data(target)


def new_state(home, previous, build, spec, key):
    from ..infrastructure.storage.database import migrate
    generation = uuid4().hex
    state = dict(previous or {"instance": uuid4().hex, "lan": "", "tls": "", "port": 8020})
    # Older releases coupled password setup to TLS. Migrate only the candidate
    # so a failed upgrade can still start the original HTTPS service.
    state.update(auth=bool(state.get("auth") or state["tls"]), tls="")
    state.update(generation=generation, build=build, version=spec["version"], key=key)
    target = database(home, state)
    target.parent.mkdir(parents=True, mode=0o700)
    if previous:
        snapshot(database(home, previous), target)
    migrate(target)
    validate_data(target)
    with closing(sqlite3.connect(target)) as db:
        if db.execute("PRAGMA user_version").fetchone()[0] != spec["schema"]:
            raise ValueError("数据库版本与程序不兼容")
    return state


def recovery_target(home):
    """The durable active pointer is the only commit point, including after power loss."""
    pending = read(home / "pending.json")
    active = read(home / "active.json")
    if pending and active != pending["before"] and active != pending.get("after"):
        raise RuntimeError("无法判定当前版本，保留现场，请检查升级记录。")
    return active
