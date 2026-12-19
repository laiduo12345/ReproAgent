"""Trusted workspace helper executed as the container's unprivileged user."""

import base64
import shutil
import fnmatch
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import tarfile
import time


ROOT = Path("/workspace")
MAX_FILES = 8192
MAX_BYTES = 64 * 1024**2


def within_workspace(name):
    path = ROOT / name
    if not path.is_relative_to(ROOT) or ".." in path.parts:
        raise ValueError("Path leaves the sandbox workspace.")
    for part in (path, *path.parents):
        if part == ROOT:
            break
        if part.is_symlink():
            raise ValueError("Workspace operations do not follow symbolic links.")
    return path


def workspace_files(directory):
    for path in sorted(directory.iterdir()):
        # Internal directories are not part of the experiment or a clone.
        if path.name.lower() in {".git", "__pycache__"}:
            continue
        mode = path.lstat().st_mode
        if stat.S_ISDIR(mode):
            yield path
            yield from workspace_files(path)
        elif stat.S_ISREG(mode):
            yield path
        else:
            raise ValueError("Snapshots support regular files and directories only.")


def snapshot(limit=MAX_BYTES):
    size = 0
    with tarfile.open(fileobj=sys.stdout.buffer, mode="w|", dereference=True) as archive:
        for count, path in enumerate(workspace_files(ROOT), 1):
            size += path.stat().st_size if path.is_file() else 0
            if count > (MAX_FILES if limit == MAX_BYTES else 500000) or size > limit:
                raise ValueError("Workspace exceeds the snapshot limit.")
            archive.add(path, arcname=path.relative_to(ROOT).as_posix(), recursive=False)


def restore():
    with tarfile.open(fileobj=sys.stdin.buffer, mode="r|") as archive:
        for member in archive:
            # The source is a provider snapshot, but never follow archive links on restore.
            path = within_workspace(member.name)
            if member.isdir():
                path.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("xb") as output:
                    shutil.copyfileobj(archive.extractfile(member), output, 1024 * 1024)
                path.chmod(0o755 if member.mode & 0o111 else 0o644)
            else:
                raise ValueError("Unsupported workspace archive entry.")


def sample():
    cgroup = Path("/sys/fs/cgroup")

    def usage():
        return next(
            int(line.split()[1]) for line in (cgroup / "cpu.stat").read_text().splitlines()
            if line.startswith("usage_usec ")
        )

    start_usage, start_time = usage(), time.monotonic_ns()
    time.sleep(0.1)
    millicores = round((usage() - start_usage) * 1_000_000 / (time.monotonic_ns() - start_time))
    print(json.dumps([millicores, int((cgroup / "memory.current").read_text())]))


def apply_edits():
    edits = json.load(sys.stdin)
    for name, entry in edits.items():
        if entry is None:
            path = within_workspace(name)
            path.unlink()
            for parent in path.parents:
                if parent == ROOT or any(parent.iterdir()):
                    break
                parent.rmdir()
    for name, entry in edits.items():
        if entry is not None:
            executable, encoded = entry
            path = within_workspace(name)
            path.parent.mkdir(parents=True, exist_ok=True)
            if path.is_dir():
                path.rmdir()
            path.write_bytes(base64.b64decode(encoded))
            path.chmod(0o755 if executable else 0o644)


def below(name, roots):
    return any(root == "." or name == root or name.startswith(root + "/") for root in roots)


def reap_debuggers():
    # The provider invokes this only in its private PID namespace, as the debug UID.
    if os.geteuid() != 10002 or not ROOT.is_mount():
        raise RuntimeError("Missing repair sandbox isolation")
    for _ in range(20):
        live = False
        for proc in Path("/proc").glob("[0-9]*"):
            pid = int(proc.name)
            if pid in (1, os.getpid()):
                continue
            try:
                # Non-dumpable child processes may have root-owned /proc directories.
                uid = next(line for line in (proc / "status").read_text().splitlines() if line.startswith("Uid:"))
                if uid.split()[1] == "10002":
                    live = True
                    os.kill(pid, signal.SIGKILL)
            except (ProcessLookupError, FileNotFoundError):
                pass
        if not live:
            return
        time.sleep(0.01)
    raise RuntimeError("Cannot clear background debug processes")


def freeze_dependencies():
    root = Path("/deps")
    for path in (root, *root.rglob("*")):
        if not path.is_symlink():
            # Read and traverse the prepared venv. Neither packages nor tools are writable.
            path.chmod(0o750 if path.is_dir() or path.stat().st_mode & 0o111 else 0o640)


def restrict_workspace():
    # Only the trusted helper owns the files and directory entries. UID 10002 shares the
    # group but cannot chmod, replace or link files. New names go through the write tools.
    scope = json.load(sys.stdin)
    ROOT.chmod(0o750)
    for path in workspace_files(ROOT):
        name = path.relative_to(ROOT).as_posix()
        if below(name, scope["protected"]):
            path.chmod(0o700 if path.is_dir() else 0o600)
        elif path.is_dir():
            path.chmod(0o750)
        else:
            mode = 0o660 if below(name, scope["writable"]) else 0o640
            path.chmod(mode | (0o110 if path.stat().st_mode & 0o111 else 0))


def grep_files(path, pattern, protected, *, include=None, case_insensitive=False, context_lines=0, limit=64):
    # This helper runs in a short-lived, isolated Python process. Bound regex time
    # independently from the outer Docker deadline, including catastrophic backtracking.
    def expired(*_):
        raise TimeoutError

    signal.signal(signal.SIGALRM, expired)
    signal.setitimer(signal.ITIMER_REAL, 1)
    matches = []
    try:
        regex = re.compile(pattern, re.IGNORECASE if case_insensitive else 0)
        directory = within_workspace(path)
        entries = workspace_files(directory) if directory.is_dir() else (directory,)
        # rg is only an accelerator. Give it the exact already-filtered paths, never a directory.
        entries = [item for item in entries if item.is_file() and not below(item.relative_to(ROOT).as_posix(), protected)]
        if entries and Path("/usr/bin/rg").is_file():
            try:
                command = ["/usr/bin/rg", "--no-config", "-l", "-0"]
                if case_insensitive:
                    command.append("-i")
                result = subprocess.run([*command, "-e", pattern, "--", *map(str, entries)],
                                        capture_output=True, timeout=0.5, check=False)
                if result.returncode in (0, 1):
                    found = set(result.stdout.split(b"\0"))
                    entries = [p for p in entries if os.fsencode(p) in found]
            except (OSError, subprocess.TimeoutExpired):
                pass
        for entry in entries:
            name = entry.relative_to(ROOT).as_posix()
            if below(name, protected) or not entry.is_file():
                continue
            if include and not (fnmatch.fnmatchcase(name, include) or fnmatch.fnmatchcase(entry.name, include)):
                continue
            with entry.open("rb") as source:
                if b"\0" in source.read(4096):
                    continue
                source.seek(0)
                lines = [line[:16384].decode(errors="replace").rstrip("\r\n") for line in source]
                for index, text in enumerate(lines):
                    if match := regex.search(text):
                        start = max(0, match.start() - 100)
                        row = {"path": name, "line": index + 1, "text": text[start:start + 400]}
                        if context_lines:
                            row["before"] = [x[:160] for x in lines[max(0, index-context_lines):index]]
                            row["after"] = [x[:160] for x in lines[index+1:index+1+context_lines]]
                        matches.append(row)
                        if len(matches) == limit:
                            return matches
        return matches
    except TimeoutError:
        if matches:
            matches[-1]["partial"] = True
            return matches
        return None
    except (re.error, OverflowError, RecursionError):
        return None
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)


def main():
    operation, *args = sys.argv[1:]
    if operation == "freeze_deps":
        freeze_dependencies()
    elif operation == "restrict":
        restrict_workspace()
    elif operation == "grep":
        print(json.dumps(grep_files(*args, **json.load(sys.stdin))))
    elif operation == "reap":
        reap_debuggers()
    elif operation in {"debug", "experiment"}:
        os.chdir(within_workspace(args[0]))
        env = os.environ if operation == "experiment" else {
            "PATH": os.environ["PATH"], "HOME": "/tmp", "TMPDIR": "/tmp", "LANG": "C.UTF-8",
            "PYTHONDONTWRITEBYTECODE": "1", "OPENBLAS_NUM_THREADS": "1",
            "PYTEST_ADDOPTS": "-o cache_dir=/tmp/pytest-cache",
        }
        try:
            child = subprocess.Popen(args[2:], env=env, start_new_session=True)
        except OSError as exc:
            print(exc.strerror, file=sys.stderr)
            sys.exit(127)
        try:
            # The host may freeze the container while a budget decision is pending.
            # Its supervisor separately enforces the exact active-time deadline.
            left = int(args[1]) / 1000
            while True:
                started = time.monotonic()
                try:
                    rc = child.wait(timeout=min(left, 0.25))
                    break
                except subprocess.TimeoutExpired:
                    left -= min(0.25, time.monotonic() - started)
                    if left <= 0:
                        raise
        except subprocess.TimeoutExpired:
            try:
                os.killpg(child.pid, signal.SIGTERM)
                child.wait(timeout=2)
            except (ProcessLookupError, subprocess.TimeoutExpired):
                pass
            rc = 124
            print("Command timed out after " + args[1] + " ms", file=sys.stderr)
        finally:
            # Kill remaining descendants even if the group leader exited on TERM.
            try:
                os.killpg(child.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            child.wait()
        sys.exit(rc if rc >= 0 else 128 - rc)
    elif operation == "exec":
        os.chdir(within_workspace(args[0]))
        os.execvp(args[1], args[1:])
    elif operation == "read":
        path = within_workspace(args[0])
        if not path.is_file():
            sys.exit(66)
        with path.open("rb") as source:
            start, stop = map(int, args[1:])
            source.seek(start)
            sys.stdout.buffer.write(source.read(stop - start))
    elif operation == "write":
        path = within_workspace(args[0])
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(sys.stdin.buffer.read())
    elif operation == "list":
        directory = within_workspace(args[0])
        if not directory.is_dir():
            sys.exit(66)
        print(json.dumps([entry.relative_to(ROOT).as_posix() for entry in workspace_files(directory) if entry.is_file()]))
    elif operation == "snapshot":
        snapshot(*map(int, args))
    elif operation == "restore":
        restore()
    elif operation == "apply":
        apply_edits()
    elif operation == "sample":
        sample()
    else:
        raise ValueError("Unknown workspace operation.")


if __name__ == "__main__":
    main()
