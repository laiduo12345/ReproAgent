from dataclasses import asdict
from typing import Annotated, Literal, Protocol

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

from reproagent.domain.ports import ArtifactStore
from reproagent.infrastructure.sandbox.planning import EnvironmentPlanner

from .gateway import ToolGateway


class PublicResearch(Protocol):
    async def search(self, query: str, *, limit: int) -> list[dict[str, str]]: ...

    async def fetch(
        self, url: str, *, offset: int = 0, length: int = 6000, search_term: str | None = None,
    ) -> dict[str, str]: ...


def create_research_server(
    source: PublicResearch,
    artifacts: ArtifactStore,
    *,
    readable_artifacts: frozenset[str],
    gateway: ToolGateway,
    planner: EnvironmentPlanner | None = None,
) -> FastMCP:
    """Create a tool server bound to a read-only research grant."""
    server = FastMCP("research-mcp", middleware=[gateway], mask_error_details=True)

    @server.tool(annotations={"readOnlyHint": True, "openWorldHint": True})
    async def search_public(
        query: Annotated[str, Field(min_length=1, max_length=512)],
        limit: Annotated[int, Field(ge=1, le=10)] = 5,
    ) -> list[dict[str, str]]:
        """Search configured public documentation and community sources."""
        return await source.search(query, limit=limit)

    @server.tool(annotations={"readOnlyHint": True, "openWorldHint": True})
    async def fetch_public(
        url: str, offset: Annotated[int, Field(ge=0, le=512_000)] = 0,
        length: Annotated[int, Field(ge=1, le=6000)] = 6000,
        search_term: Annotated[str, Field(min_length=1, max_length=128)] | None = None,
    ) -> dict[str, str]:
        """Read text from a character offset or the next literal match at or after that offset."""
        return await source.fetch(url, offset=offset, length=length, search_term=search_term)

    if planner is not None:
        @server.tool(annotations={"readOnlyHint": True, "openWorldHint": False})
        async def inspect_environment() -> dict:
            """Inspect local experiment runtimes, installed packages, capabilities and offline wheels."""
            return asdict(await planner.inventory())

    @server.tool(annotations={"readOnlyHint": True, "openWorldHint": False})
    async def read_artifact_slice(
        artifact_id: str,
        start: Annotated[int, Field(ge=0)],
        stop: Annotated[int, Field(ge=0)],
        unit: Literal["byte", "line"] = "byte",
    ) -> str:
        """Read an authorized end-exclusive artifact slice."""
        if artifact_id not in readable_artifacts:
            raise ToolError("Artifact is outside the research grant")
        limit = 16_384 if unit == "byte" else 100
        if not 0 <= stop - start <= limit:
            raise ToolError("Artifact slice is outside the permitted range")
        data = await artifacts.read_slice(artifact_id, start=start, stop=stop, unit=unit)
        return data[:16_384].decode("utf-8", errors="replace")

    return server
