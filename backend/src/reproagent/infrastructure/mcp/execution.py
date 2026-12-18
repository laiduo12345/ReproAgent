from reproagent.application.agents.tool_executor import ToolExecutor
from collections.abc import Awaitable, Callable
from typing import Annotated

from fastmcp import FastMCP
from pydantic import Field

from reproagent.domain.ports import CommandOutput, CommandResult, SandboxProvider, WorkspaceInputError

from .gateway import ToolGateway
from reproagent.application.agents.errors import ToolExecutionError


async def _query[T](operation: Awaitable[T]) -> T:
    try:
        return await operation
    except WorkspaceInputError as error:
        raise ToolExecutionError(str(error)) from None


def create_execution_server(
    provider: SandboxProvider,
    *,
    sandbox_id: str,
    gateway: ToolGateway,
    reset: Callable[[], Awaitable[str]] | None = None,
    on_output: Callable[[CommandOutput], Awaitable[None]] | None = None,
    on_command: Callable[[tuple[str, ...], str, CommandResult | None], Awaitable[dict[str, str | bool]]] | None = None,
    local: bool = False,
    preparing: bool = False,
) -> FastMCP | ToolExecutor:
    """Bind execution tools to one caller-assigned sandbox."""
    server = ToolExecutor(gateway, preparing=preparing) if local else FastMCP("execution-mcp", middleware=[gateway], mask_error_details=True)

    policy = gateway.guard.scope.experiment
    if policy and reset and gateway.guard.autonomous:
        @server.tool
        async def reset_environment() -> None:
            """Discard this candidate's files and packages. Rebuild from the original lock. Quotas are retained."""
            nonlocal sandbox_id
            sandbox_id = await reset()

    if policy and policy.variables and gateway.guard.autonomous:
        @server.tool
        async def set_variable(name: str, value: Annotated[str, Field(max_length=2048)] | None) -> None:
            """Set an approved non-secret variable for all following commands and reconstruction. Null unsets it."""
            provider.configure_variable(sandbox_id, name, value)

    @server.tool
    async def exec_cmd(
        argv: Annotated[list[str], Field(min_length=1, max_length=64)],
        timeout_ms: Annotated[int, Field(ge=1, le=120_000)] = 30_000,
        cwd: str = ".",
    ) -> dict[str, str | int | bool]:
        """Run argv in the isolated workspace. Use /tmp for scratch and file tools for new names."""
        result = None
        preview = {}
        try:
            result = await provider.exec_cmd(
                sandbox_id, tuple(argv), timeout_ms=timeout_ms, cwd=cwd, on_output=on_output,
                **({"repair": True} if gateway.guard.autonomous else {}),
            )
        finally:
            if on_command:
                preview = await on_command(tuple(argv), cwd, result)
        return {
            "exit_code": result.exit_code,
            "elapsed_ms": result.elapsed_ms,
            "stdout": result.stdout.decode("utf-8", errors="replace"),
            "stderr": result.stderr.decode("utf-8", errors="replace"),
            "truncated": result.truncated,
            **preview,
        }

    @server.tool
    async def read_file(
        path: str, start: Annotated[int, Field(ge=0)] = 0,
        stop: Annotated[int, Field(ge=0)] = 16_384,
    ) -> str:
        """Read UTF-8 text from [start, stop) in bytes, up to 16384 bytes per call."""
        if not 0 <= stop - start <= 16_384:
            raise ToolExecutionError("File slice is outside the permitted range")
        data = await _query(provider.read_file(sandbox_id, path, start=start, stop=stop))
        return data.decode("utf-8", errors="replace")

    @server.tool
    async def write_file(path: str, content: Annotated[str, Field(max_length=65_536)]) -> None:
        """Write text inside the assigned sandbox."""
        await provider.write_file(sandbox_id, path, content.encode())

    @server.tool
    async def edit_file(
        path: str, old_text: Annotated[str, Field(min_length=1, max_length=65_536)],
        new_text: Annotated[str, Field(max_length=65_536)], replace_all: bool = False,
    ) -> dict[str, int]:
        """Replace one exact UTF-8 substring. Multiple matches require replace_all=true."""
        limit = 16 * 1024**2
        source = await _query(provider.read_file(sandbox_id, path, start=0, stop=limit))
        try:
            text = source.decode()
        except UnicodeDecodeError:
            raise ToolExecutionError("Expected a UTF-8 text file") from None
        count = text.count(old_text)
        if not count:
            raise ToolExecutionError("No exact match. Read the file again")
        if count > 1 and not replace_all:
            raise ToolExecutionError("More than one match. Supply more context or set replace_all")
        if len(source) + count * (len(new_text.encode()) - len(old_text.encode())) > limit:
            raise ToolExecutionError("Replacement exceeds the workspace limit")
        await provider.write_file(sandbox_id, path, text.replace(old_text, new_text).encode())
        return {"replaced": count}

    @server.tool
    async def grep_files(
        pattern: Annotated[str, Field(min_length=1, max_length=512)], path: str = ".",
    ) -> list[dict]:
        """Search visible text files by regex. Up to 64 matches, first 16 KiB per line, 1-based lines."""
        matches = await _query(provider.grep_files(sandbox_id, pattern, path, protected=gateway.guard.protected))
        return [m for m in matches if gateway.guard.visible(m["path"])]

    @server.tool
    async def apply_patch(patch: Annotated[str, Field(min_length=1, max_length=131_072)]) -> None:
        """Apply a unified patch inside the assigned sandbox."""
        await _query(provider.apply_patch(sandbox_id, patch.encode()))

    @server.tool
    async def list_files(path: str = ".") -> list[dict[str, str | bool]]:
        """List visible workspace files and whether each may be modified."""
        guard = gateway.guard
        return [
            {"path": name, "writable": guard._in_scope(name)}
            for name in await _query(provider.list_files(sandbox_id, path)) if guard.visible(name)
        ]

    @server.tool
    async def export_diff() -> str:
        """Return the assigned sandbox's working tree diff."""
        return (await provider.export_diff(sandbox_id)).decode("utf-8", errors="replace")

    return server
