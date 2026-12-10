"""Trusted workspace helper executed as the container's unprivileged user."""

import base64
import io
import json
import os
from pathlib import Path
import stat
import sys
import tarfile
import time


ROOT = Path("/workspace")
MAX_FILES = 2048
MAX_BYTES = 16 * 1024**2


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
        if path.name in {".git", "__pycache__"}:
            continue
        mode = path.lstat().st_mode
        if stat.S_ISDIR(mode):
            yield path
            yield from workspace_files(path)
        elif stat.S_ISREG(mode):
            yield path
        else:
            raise ValueError("Snapshots support regular files and directories only.")


def snapshot():
    size = 0
    with tarfile.open(fileobj=sys.stdout.buffer, mode="w|", dereference=True) as archive:
        for count, path in enumerate(workspace_files(ROOT), 1):
            size += path.stat().st_size if path.is_file() else 0
            if count > MAX_FILES or size > MAX_BYTES:
                raise ValueError("Workspace exceeds the snapshot limit.")
            archive.add(path, arcname=path.relative_to(ROOT).as_posix(), recursive=False)


def restore():
    with tarfile.open(fileobj=io.BytesIO(sys.stdin.buffer.read()), mode="r:") as archive:
        for member in archive:
            # The source is a provider snapshot, but never follow archive links on restore.
            path = within_workspace(member.name)
            if member.isdir():
                path.mkdir(parents=True, exist_ok=True)
            elif member.isfile():
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("xb") as output:
                    output.write(archive.extractfile(member).read())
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


def main():
    operation, *args = sys.argv[1:]
    if operation == "exec":
        os.chdir(within_workspace(args[0]))
        os.execvp(args[1], args[1:])
    elif operation == "read":
        path = within_workspace(args[0])
        if not path.is_file():
            raise ValueError("Expected a regular workspace file.")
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
        print(json.dumps([entry.relative_to(ROOT).as_posix() for entry in workspace_files(directory) if entry.is_file()]))
    elif operation == "snapshot":
        snapshot()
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
