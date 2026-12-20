"""Compute and validate patches against a private Git index, outside the experiment."""

import base64
from dataclasses import dataclass, field
from hashlib import file_digest
import io
import json
import os
from pathlib import Path
import subprocess
import tarfile
import tempfile

from reproagent.domain.ports import SandboxError, WorkspaceInputError
from . import patch_v4a


@dataclass(frozen=True)
class Entry:
    mode: str
    data: bytes


@dataclass(frozen=True)
class DiskEntry:
    mode: str
    digest: bytes
    archive: Path = field(compare=False)
    offset: int = field(compare=False)
    size: int = field(compare=False)

    @property
    def data(self):
        if self.size > 64 << 20:
            raise WorkspaceInputError("Edit a smaller source file. Large datasets must remain immutable.")
        with self.archive.open("rb") as stream:
            stream.seek(self.offset)
            return stream.read(self.size)


def files_in(archive: bytes | Path) -> dict[str, Entry | DiskEntry]:
    if isinstance(archive, Path):
        with tarfile.open(archive, "r:") as stream:
            return {
                item.name: DiskEntry("100755" if item.mode & 0o111 else "100644",
                                     file_digest(stream.extractfile(item), "sha256").digest(),
                                     archive, item.offset_data, item.size)
                for item in stream if item.isfile()
            }
    if not archive:
        return {}
    with tarfile.open(fileobj=io.BytesIO(archive), mode="r:") as stream:
        return {
            member.name: Entry(
                "100755" if member.mode & 0o111 else "100644",
                stream.extractfile(member).read(),
            )
            for member in stream if member.isfile()
        }


class GitIndex:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.env = {
            "PATH": os.defpath, "HOME": str(root), "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull, "LC_ALL": "C",
        }
        self.run("init", "--quiet", "--template=")

    def run(self, *args: str, data: bytes | None = None) -> bytes:
        try:
            result = subprocess.run(
                (os.getenv("REPROAGENT_GIT", "git"), *args), cwd=self.root, env=self.env, input=data,
                capture_output=True, timeout=15, check=True,
            )
        except subprocess.CalledProcessError as error:
            if args[0] == "apply":
                raise WorkspaceInputError("Patch did not apply. Read the file again") from error
            message = error.stderr.decode("utf-8", errors="replace").strip()
            raise SandboxError(f"Git {args[0]} failed: {message}") from error
        except (OSError, subprocess.TimeoutExpired) as error:
            raise SandboxError(f"Git {args[0]} could not complete: {error}") from error
        return result.stdout

    def tree(self, entries: dict[str, Entry | DiskEntry]) -> bytes:
        self.run("read-tree", "--empty")
        index = bytearray()
        for path, entry in entries.items():
            oid = self.run("hash-object", "-w", "--stdin", data=entry.data).strip()
            index.extend(entry.mode.encode() + b" " + oid + b"\t" + path.encode() + b"\0")
        self.run("update-index", "-z", "--index-info", data=bytes(index))
        return self.run("write-tree").strip()


def diff(state_dir: Path, before: bytes | Path, after: bytes | Path, *, check_path=None) -> bytes:
    if isinstance(before, Path) and before == after:
        return b""
    with tempfile.TemporaryDirectory(dir=state_dir, prefix="git-") as temporary:
        git = GitIndex(Path(temporary))
        original, edited = files_in(before), files_in(after)
        if check_path:
            for path in original.keys() | edited.keys():
                if original.get(path) != edited.get(path):
                    check_path(path)
        if isinstance(before, Path):
            for path in original.keys() & edited.keys():
                if original[path] == edited[path]:
                    del original[path], edited[path]
        a = git.tree(original)
        b = git.tree(edited)
        return git.run(
            "diff", "--no-ext-diff", "--no-textconv", "--no-renames", "--binary",
            a.decode(), b.decode(),
        )


def patch_edits(state_dir: Path, before: bytes | Path, patch: bytes) -> bytes:
    if patch.startswith(b"*** Begin Patch"):
        return patch_v4a.resolve(files_in(before), patch.decode())
    with tempfile.TemporaryDirectory(dir=state_dir, prefix="git-") as temporary:
        git = GitIndex(Path(temporary))
        entries = files_in(before)
        if isinstance(before, Path):
            # Use Git's path parser for quoted names, spaces and non-ASCII filenames.
            stats = git.run("apply", "--numstat", "--recount", "-z", data=patch)
            paths = {row.split(b"\t", 2)[-1].decode() for row in stats.split(b"\0") if row}
            entries = {k: v for k, v in entries.items() if k in paths}
        old_tree = git.tree(entries).decode()
        git.run("apply", "--cached", "--recount", "--whitespace=nowarn", data=patch)
        changed = git.run(
            "diff", "--cached", "--name-only", "--no-renames", "-z", old_tree,
        ).decode().split("\0")[:-1]
        staged = {}
        for item in git.run("ls-files", "--stage", "-z").split(b"\0")[:-1]:
            metadata, path = item.split(b"\t", 1)
            mode, oid, _ = metadata.decode().split(" ")
            staged[path.decode()] = (mode, oid)
        edits = {}
        for path in changed:
            if path not in staged:
                edits[path] = None
                continue
            mode, oid = staged[path]
            if mode not in {"100644", "100755"}:
                raise SandboxError("Patches can only create regular files.")
            data = git.run("cat-file", "blob", oid)
            edits[path] = [mode == "100755", base64.b64encode(data).decode()]
        return json.dumps(edits).encode()
