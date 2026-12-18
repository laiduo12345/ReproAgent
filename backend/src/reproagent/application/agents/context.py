from collections.abc import Sequence
from dataclasses import dataclass
from io import BytesIO
import re
from typing import Literal
from typing import BinaryIO

from reproagent.domain.models import ArtifactRef
from reproagent.infrastructure.storage.runtime_records import Record
from reproagent.domain.ports import ArtifactStore


@dataclass(frozen=True, slots=True)
class ContextOutput:
    text: str
    artifact: ArtifactRef | None = None


class ContextBuilder:
    def __init__(self, artifacts: ArtifactStore, *, threshold: int = 8_192) -> None:
        if threshold < 16:
            raise ValueError("Context threshold must be at least 16 bytes")
        self._artifacts = artifacts
        self._threshold = threshold

    @property
    def store(self):
        return self._artifacts

    async def publish_log(self, chunks):
        # CommandLogs has already reserved and measured both streams.
        return await self._artifacts.publish(chunks, media_type="text/plain")

    async def retain_prior_checks(self, prior: Sequence[str], *, latest: str) -> ContextOutput:
        history = "\n\n".join(prior)
        if not history or len(history.encode()) + len(latest.encode()) <= self._threshold:
            return ContextOutput(history)

        stored = await self.retain(history.encode(), always_publish=True)
        return ContextOutput("", stored.artifact)

    async def retain(
        self, data: bytes, *, media_type: str = "text/plain", always_publish: bool = False,
    ) -> ContextOutput:
        return await self.retain_stream(
            BytesIO(data), media_type=media_type, always_publish=always_publish,
        )

    async def retain_stream(
        self, stream: BinaryIO, *, media_type: str = "text/plain", always_publish: bool = False,
    ) -> ContextOutput:
        stream.seek(0, 2)
        length = stream.tell()
        stream.seek(0)
        if length <= self._threshold and not always_publish:
            return ContextOutput(stream.read().decode(errors="replace"))

        async def chunks():
            while chunk := stream.read(65_536):
                yield chunk

        record = Record()
        await record.start(length)
        record.size = length
        artifact = None
        try:
            artifact = await self._artifacts.publish(chunks(), media_type=media_type)
        finally:
            await record.finish(artifact is not None)
        text = self.preview(stream, limit=self._threshold, marker=f"artifact_id={artifact.artifact_id}")
        return ContextOutput(text, artifact)

    @staticmethod
    def preview(stream: BinaryIO, *, limit: int, marker: str) -> str:
        return preview_stream(stream, TruncationPolicy(limit, "bytes"), marker)


@dataclass(frozen=True, slots=True)
class TruncationPolicy:
    limit: int = 3000
    unit: Literal["tokens", "bytes"] = "tokens"
    head_percent: int = 50

    def size(self, text: str) -> int:
        return len(text.encode()) if self.unit == "bytes" else estimate_tokens(text)


def estimate_tokens(text: str) -> int:
    """Approximate four ASCII characters or 1.3 non-ASCII characters per token."""
    non_ascii = 0 if text.isascii() else len(re.sub(r"[\x00-\x7f]+", "", text))
    return ((len(text) - non_ascii) * 13 + non_ascii * 40 + 51) // 52


def _edge(text, policy, limit, tail=False):
    # Search by code point. Oversized single-line output still retains both ends.
    low, high = 0, min(len(text), limit * 4)
    while low < high:
        mid = (low + high + 1) // 2
        if policy.size(text[-mid:] if tail else text[:mid]) <= limit:
            low = mid
        else:
            high = mid - 1
    if not low:
        return ""
    edge = text[-low:] if tail else text[:low]
    split = edge.find("\n") if tail else edge.rfind("\n")
    if tail and 0 <= split < low // 3:
        return edge[split + 1:]
    if not tail and split > low * 2 // 3:
        return edge[:split]
    return edge


def _truncate(head, tail, policy, marker, lines, size):
    first = policy.limit * policy.head_percent // 100
    head = _edge(head, policy, first)
    tail = _edge(tail, policy, policy.limit - first, True)
    removed = max(0, size - policy.size(head) - policy.size(tail))
    return (f"{head}\n[… Total output lines: {lines}. ~{removed} {policy.unit} truncated. "
            f"{marker} …]\n{tail}")


def formatted_truncate_text(text: str, policy: TruncationPolicy, marker: str = "") -> str:
    size = policy.size(text)
    if size <= policy.limit:
        return text
    lines = text.count("\n") + int(not text.endswith("\n"))
    return _truncate(text, text, policy, marker, lines, size)


def preview_stream(stream, policy, marker):
    """Bound resident memory even for a single line spanning the task's entire quota."""
    length = stream.seek(0, 2)
    stream.seek(0)
    bound = policy.limit * (1 if policy.unit == "bytes" else 6)
    if length <= bound:
        return formatted_truncate_text(stream.read().decode(errors="replace"), policy, marker)
    lines = 0
    while data := stream.read(65536):
        lines += data.count(b"\n")
        terminated = data.endswith(b"\n")
    stream.seek(0)
    head = stream.read(bound).decode(errors="ignore")
    stream.seek(-bound, 2)
    tail = stream.read(bound).decode(errors="ignore")
    size = length if policy.unit == "bytes" else round(policy.size(head + tail) * length / (bound * 2))
    return _truncate(head, tail, policy, marker, lines + int(not terminated), size)
