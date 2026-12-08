from collections.abc import Callable
from pathlib import Path

from reproagent.domain.ports import CommandResult, SandboxError


class FakeSandbox:
    """Local workspace fixture. Commands return scripted results without launching a process."""

    def __init__(self, root: Path, *, sandbox_id: str = "test-workspace") -> None:
        self._root = root.resolve()
        self._sandbox_id = sandbox_id
        self.commands: list[tuple[tuple[str, ...], int, str]] = []
        self.patches: list[bytes] = []
        self.patch_handler: Callable[[bytes], None] | None = None
        self.command_result = CommandResult(exit_code=0, elapsed_ms=1, stdout=b"ok", stderr=b"")

    def _path(self, sandbox_id: str, path: str) -> Path:
        if sandbox_id != self._sandbox_id:
            raise SandboxError("Unknown test workspace")
        target = (self._root / path).resolve()
        if Path(path).is_absolute() or not target.is_relative_to(self._root):
            raise SandboxError("Path is outside the test workspace")
        return target

    async def exec_cmd(self, sandbox_id, argv, *, timeout_ms, cwd=".", on_output=None):
        self._path(sandbox_id, cwd)
        self.commands.append((argv, timeout_ms, cwd))
        return self.command_result

    async def read_file(self, sandbox_id: str, path: str, *, start: int, stop: int) -> bytes:
        with self._path(sandbox_id, path).open("rb") as file:
            file.seek(start)
            return file.read(stop - start)

    async def write_file(self, sandbox_id: str, path: str, content: bytes) -> None:
        self._path(sandbox_id, path).write_bytes(content)

    async def apply_patch(self, sandbox_id: str, patch: bytes) -> None:
        self._path(sandbox_id, ".")
        self.patches.append(patch)
        if self.patch_handler:
            self.patch_handler(patch)

    async def list_files(self, sandbox_id: str, path: str = ".") -> tuple[str, ...]:
        root = self._path(sandbox_id, path)
        return tuple(sorted(
            item.relative_to(self._root).as_posix() for item in root.rglob("*")
            if not item.is_symlink() and item.is_file()
        ))

    async def export_diff(self, sandbox_id: str) -> bytes:
        self._path(sandbox_id, ".")
        return b"\n".join(self.patches)
