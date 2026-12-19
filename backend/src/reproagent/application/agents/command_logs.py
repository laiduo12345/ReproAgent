"""Capture each sandbox command independently, including output beyond its model preview."""

from contextlib import ExitStack
import json
from tempfile import SpooledTemporaryFile

from reproagent.domain.models import ArtifactRef
from reproagent.domain.ports import BudgetExceeded, CommandOutput, CommandResult
from reproagent.infrastructure.storage.runtime_records import Record

from .context import ContextBuilder


class CommandLogs:
    def __init__(
        self, stack: ExitStack, builder: ContextBuilder, artifacts: list[ArtifactRef], diagnostics: list[dict],
    ):
        self.builder = builder
        self.record = Record()
        self.artifacts = artifacts
        self.readable = []
        self.diagnostics = diagnostics
        self.streams = {
            name: stack.enter_context(SpooledTemporaryFile(max_size=65_536)) for name in ("stdout", "stderr")
        }

    async def capture(self, chunk: CommandOutput) -> None:
        await self.record.write(self.streams[chunk.stream], chunk.data)

    async def publish(
        self, argv: tuple[str, ...], cwd: str, result: CommandResult | None,
    ) -> dict[str, str | bool]:
        preview = {"truncated": bool(result and result.truncated)}
        status = {
            "exit_code": result.exit_code if result else None,
            "elapsed_ms": result.elapsed_ms if result else None,
            "interrupted": result is None,
        }
        record, self.record = self.record, Record()
        ref = None
        try:
            already_interrupted = record.interrupted
            await record.start()
            if result and not record.size and not already_interrupted:
                try:
                    for name, stream in self.streams.items():
                        await record.write(stream, getattr(result, name))
                except BudgetExceeded:
                    record.interrupted = True
            separators = {name: f"\n--- {name} ---\n".encode() for name in self.streams}

            def header():
                status["record_limit"] = record.interrupted
                return json.dumps({"argv": argv, "cwd": cwd, **status}, ensure_ascii=False).encode()

            # Include command metadata and stream separators in the actual persisted byte count.
            overhead = sum(map(len, separators.values()))
            await record.ensure(overhead + len(header()))
            if record.limit is not None and record.size + overhead + len(header()) > record.limit:
                record.interrupted = True
                available = record.limit - overhead - len(header())
                if available < 0:
                    raise BudgetExceeded("record_bytes")
                for stream in self.streams.values():
                    keep = min(available, stream.tell())
                    stream.truncate(keep)
                    stream.seek(keep)
                    available -= keep

            async def chunks():
                yield header()
                for name, stream in self.streams.items():
                    yield separators[name]
                    stream.seek(0)
                    while data := stream.read(65_536):
                        yield data

            for name, stream in self.streams.items():
                if stream.tell() > 48_000:
                    preview["truncated"] = True
                preview[name] = self.builder.preview(stream, limit=48_000, marker="see full command log")
            ref = await self.builder.publish_log(chunks())
            record.size = ref.size_bytes
        finally:
            for stream in self.streams.values():
                stream.seek(0)
                stream.truncate()
            await record.finish(ref is not None)
        self.artifacts.append(ref)
        self.readable.append(ref)
        self.diagnostics.append(dict(operation="exec_cmd", artifact_id=ref.artifact_id, **status))
        if record.interrupted and not already_interrupted:
            raise BudgetExceeded("record_bytes")
        return {"log_artifact_id": ref.artifact_id, **preview}
