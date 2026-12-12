from collections.abc import Awaitable, Callable
from typing import Annotated

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

from .gateway import ToolGateway

from reproagent.domain.ports import CommandOutput, SandboxProvider


def create_execution_server(
    provider: SandboxProvider,
    *,
    sandbox_id: str,
    gateway: ToolGateway,
    on_output: Callable[[CommandOutput], Awaitable[None]] | None = None,
) -> FastMCP:
    """Bind execution tools to one caller-assigned sandbox."""
    server = FastMCP("execution-mcp", middleware=[gateway], mask_error_details=True)

    @server.tool
    async def exec_cmd(
        argv: Annotated[list[str], Field(min_length=1, max_length=64)],
        timeout_ms: Annotated[int, Field(ge=1, le=120_000)] = 30_000,
        cwd: str = ".",
    ) -> dict[str, str | int | bool]:
        """Run an argument vector through the configured sandbox provider."""
        result = await provider.exec_cmd(
            sandbox_id, tuple(argv), timeout_ms=timeout_ms, cwd=cwd, on_output=on_output,
        )
        return {
            "exit_code": result.exit_code,
            "elapsed_ms": result.elapsed_ms,
            "stdout": result.stdout.decode("utf-8", errors="replace"),
            "stderr": result.stderr.decode("utf-8", errors="replace"),
            "truncated": result.truncated,
        }

    @server.tool
    async def read_file(
        path: str, start: Annotated[int, Field(ge=0)] = 0,
        stop: Annotated[int, Field(ge=0)] = 16_384,
    ) -> str:
        """Read an end-exclusive text slice inside the assigned sandbox."""
        if not 0 <= stop - start <= 16_384:
            raise ToolError("File slice is outside the permitted range")
        data = await provider.read_file(sandbox_id, path, start=start, stop=stop)
        return data.decode("utf-8", errors="replace")

    @server.tool
    async def write_file(path: str, content: Annotated[str, Field(max_length=65_536)]) -> None:
        """Write text inside the assigned sandbox."""
        await provider.write_file(sandbox_id, path, content.encode())

    @server.tool
    async def apply_patch(patch: Annotated[str, Field(min_length=1, max_length=131_072)]) -> None:
        """Apply a unified patch inside the assigned sandbox."""
        await provider.apply_patch(sandbox_id, patch.encode())

    @server.tool
    async def list_files(path: str = ".") -> list[str]:
        """List files under a path in the assigned sandbox."""
        return list(await provider.list_files(sandbox_id, path))

    @server.tool
    async def export_diff() -> str:
        """Return the assigned sandbox's working tree diff."""
        return (await provider.export_diff(sandbox_id)).decode("utf-8", errors="replace")

    return server
