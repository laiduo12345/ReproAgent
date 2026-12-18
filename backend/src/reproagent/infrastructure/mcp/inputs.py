"""Task-scoped, read-only views. Mask before slicing so offsets cannot bypass redaction."""
from io import BytesIO
from itertools import islice
import mimetypes
import re

from reproagent.domain.models import ArtifactRef, OracleFile
from reproagent.domain.ports import ArtifactStore
from reproagent.infrastructure.search.public import _SENSITIVE


_KEYS = re.compile(
    r"""(?im)(?<![\w.-])(?:[\w.-]{0,100}(?:password|passwd|secret|token|api[_-]?key|access[_-]?key|authorization|cookie|"""
    r"""credential|private[_-]?key|signature|database_url)[\w.-]{0,100}['"]?\s*[:=]\s*)[^\r\n]+"""
)
_PEM = re.compile(r"-----BEGIN [^-]*PRIVATE KEY-----.*?(?:-----END [^-]*PRIVATE KEY-----|\Z)", re.S)
_URI = re.compile(r"\b\w+://[^\s/]+@[^\s]+")
_ENV = re.compile(r"(?m)^([ \t]*(?:export[ \t]+)?[\w.-]+[ \t]*=[ \t]*)[^\r\n]*")


def redact(value: str) -> str:
    def mask(match):
        return re.sub(r"[^\r\n]+", lambda m: "*" * len(m[0].encode(errors="surrogateescape")), match[0])

    for pattern in (_PEM, _URI, _KEYS, _SENSITIVE):
        value = pattern.sub(mask, value)
    return value


class TaskInputs:
    def __init__(self, store: ArtifactStore, files: tuple[OracleFile, ...] = (),
                 references: tuple[ArtifactRef, ...] = ()):
        self.store = store
        self.items = {}
        self._cache = {}
        for artifact, name, role in [
            *((item.artifact, item.path, "workspace") for item in files),
            *((item, getattr(item, "filename", None), "reference") for item in references),
        ]:
            mime = mimetypes.guess_type(name or "")[0] or "text/plain"
            self.items.setdefault(artifact.artifact_id, dict(
                artifact_id=artifact.artifact_id, filename=name, size_bytes=artifact.size_bytes,
                media_type=mime, role=role,
            ))

    async def read(self, key: str, start: int, stop: int, unit: str = "byte") -> str:
        if key not in self._cache:
            self._cache[key] = await self._masked(self.items[key])
        data = self._cache[key]
        if unit == "line":
            data = b"".join(islice(BytesIO(data), start, stop))
        else:
            data = data[start:stop]
        return data[:16384].decode(errors="replace")

    async def _masked(self, item: dict) -> bytes:
        # Uploads already have a per-task size limit. Keep the original byte/line coordinates.
        data = await self.store.read_slice(item["artifact_id"], start=0, stop=item["size_bytes"], unit="byte")
        text = data.decode(errors="surrogateescape")
        if ".env" in (item["filename"] or "").casefold():
            text = _ENV.sub(lambda m: m[1] + "*" * (len(m[0].encode(errors="surrogateescape")) - len(m[1].encode())), text)
        return redact(text).encode(errors="surrogateescape")
