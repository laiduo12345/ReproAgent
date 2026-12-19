import asyncio
from reproagent.infrastructure.storage.live_budget import current
from reproagent.application.agents.tool_executor import ToolExecutor
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Annotated, Literal, Protocol

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field

from reproagent.domain.models import EnvironmentSpec, ExecutionScope, SourceEvidence, canonical_json_sha256
from reproagent.domain.ports import ArtifactStore, RunnerError, RunnerEvent
from reproagent.infrastructure.search.public import is_public_documentation_url, providers
from .inputs import TaskInputs, redact
from reproagent.infrastructure.sandbox.planning import EnvironmentPlanner

from .gateway import ToolGateway


class EvidenceRegistry:
    def __init__(self, prior=()):
        self.records = {item.evidence_id: item for item in prior}
        self.keys = {(item.source_url, item.excerpt): item.evidence_id for item in prior}
        self.warnings = []
        self.rounds = 0

    async def register(self, context, record):
        url, excerpt = record.get("url"), record.get("excerpt")
        if not is_public_documentation_url(url) or not isinstance(excerpt, str) or not excerpt.strip():
            return {"warning": "no_usable_excerpt"}
        excerpt = redact(excerpt.strip())
        key = (url, excerpt)
        if key not in self.keys:
            identifier = "source-" + canonical_json_sha256(key)[:24]
            self.keys[key] = identifier
            self.records[identifier] = SourceEvidence(
                evidence_id=identifier, source_url=url, excerpt=excerpt, retrieved_at=datetime.now(UTC),
            )
            await context.emit_event(RunnerEvent(type="research_source", message=url))
        return {"evidence_id": self.keys[key], "url": url, "excerpt": excerpt}


class PublicResearch(Protocol):
    async def search(self, query: str, *, limit: int, sources=None) -> list[dict[str, str]]: ...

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
    inputs: TaskInputs | None = None,
    registry: EvidenceRegistry | None = None,
    validate_environment=None,
    attachments_only: bool = False,
    local: bool = False,
) -> FastMCP | ToolExecutor:
    """Create a tool server bound to a read-only research grant."""
    server = ToolExecutor(gateway) if local else FastMCP("research-mcp", middleware=[gateway], mask_error_details=True)

    cache = {}
    locks = {}
    context = gateway.context

    async def search_public(
        query: Annotated[str, Field(min_length=1, max_length=512)],
        limit: Annotated[int, Field(ge=1, le=20)] = 8,
        sources: list[Literal["github", "stackoverflow", "pypi", "brave"]] | None = None,
        insufficient: bool = False,
    ) -> list[dict[str, str]]:
        """Default GitHub Issues + Stack Overflow. Use pypi for a package name alone.
        Prefer primary sources. Use brave if additional context is needed."""
        if registry is None:
            return await source.search(query, limit=limit)
        selected = tuple(sorted(providers(query, sources)))
        if not selected:
            return [{"warning": "source_unavailable_or_invalid_package"}]
        key = (query, selected, limit)
        async with locks.setdefault(key, asyncio.Lock()):
            if key not in cache:
                if not current.get() and context.remaining_searches is not None and registry.rounds >= context.remaining_searches:
                    return [{"warning": "search_round_limit"}]
                registry.rounds += 1
                try:
                    rows = await source.search(query, limit=limit, sources=selected)
                except RunnerError as exc:
                    if type(exc) is not RunnerError:
                        raise
                    rows = [{"warning": "source_unavailable"}]
                cache[key] = [await registry.register(context, row) if "url" in row else row for row in rows]
                if any("warning" in row for row in cache[key]):
                    registry.warnings.append("部分公开来源不可用，已保留其他证据。")
                    await context.emit_event(RunnerEvent(type="research_degraded", message=""))
            return cache[key]

    async def fetch_public(
        url: str, offset: Annotated[int, Field(ge=0, le=512_000)] = 0,
        length: Annotated[int, Field(ge=1, le=6000)] = 6000,
        search_term: Annotated[str, Field(min_length=1, max_length=128)] | None = None,
    ) -> dict[str, str]:
        """Read text from a character offset or the next literal match at or after that offset."""
        key = (url, offset, length, search_term)
        async with locks.setdefault(key, asyncio.Lock()):
            if key not in cache:
                try:
                    row = await source.fetch(url, offset=offset, length=length, search_term=search_term)
                except RunnerError as exc:
                    if registry is None or type(exc) is not RunnerError:
                        raise
                    registry.warnings.append("部分公开页面无法读取，已保留其他证据。")
                    await context.emit_event(RunnerEvent(type="research_degraded", message=""))
                    cache[key] = {"warning": "page_unavailable"}
                    return cache[key]
                cache[key] = await registry.register(context, row) if registry else row
            return cache[key]

    if not attachments_only:
        for method in (search_public, fetch_public):
            server.tool(method, annotations={"readOnlyHint": True, "openWorldHint": True})

    if inputs is not None:
        @server.tool(annotations={"readOnlyHint": True, "openWorldHint": False})
        async def list_task_inputs() -> list[dict]:
            """List attachments. Only workspace inputs are mounted in experiments."""
            return list(inputs.items.values())

    if validate_environment:
        @server.tool(annotations={"readOnlyHint": True, "openWorldHint": False})
        async def validate_plan_environment(environment_spec: EnvironmentSpec, execution_scope: ExecutionScope) -> dict:
            """Preflight a proposed environment and scope against confirmed constraints and the host."""
            error = await validate_environment(environment_spec, execution_scope)
            return {"valid": error is None, "problem": error}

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
        if inputs is not None:
            return await inputs.read(artifact_id, start, stop, unit)
        data = await artifacts.read_slice(artifact_id, start=start, stop=stop, unit=unit)
        return data[:16_384].decode("utf-8", errors="replace")

    return server
