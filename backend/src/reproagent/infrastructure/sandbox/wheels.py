"""Serve a constrained PyPI mirror to pip over Docker stdio, and freeze only its selections."""

import asyncio
from collections.abc import Callable
from hashlib import file_digest
from html import escape
import json
from pathlib import Path
import re
import shutil
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urljoin, urlsplit
from uuid import uuid4

from packaging.utils import parse_wheel_filename

from reproagent.domain.ports import RunnerError, SandboxError
from reproagent.infrastructure.search.public import fetch_public_bytes
from reproagent.infrastructure.storage.resources import stage_file

from .docker_client import DockerClient
from .preflight import PYPI_MIRROR, EnvironmentUnsupported, helper_limits, wheel_files

_RESOLVER = Path(__file__).with_name("_download.py").read_text(encoding="utf-8")
_LIMIT = 1024**3
_WHEEL = re.compile(r"[a-zA-Z0-9_.+-]{1,248}\.whl")


def digest_of(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


async def download_file(path, url, digest, limit, *, fetch=None, local=None, size=None):
    """Publish a verified file atomically. Never expose partial bytes to pip or apt."""
    if size is not None and size > limit:
        raise EnvironmentUnsupported("Package exceeds the single file limit.")
    temporary = path.with_name("." + uuid4().hex + ".part")
    try:
        if not path.exists():
            with stage_file(temporary) as stream:
                if local is not None:
                    if local.stat().st_size > limit:
                        raise EnvironmentUnsupported("Local wheel exceeds size limit.")
                    with local.open("rb") as source:
                        await asyncio.to_thread(shutil.copyfileobj, source, stream)
                else:
                    await (fetch or fetch_public_bytes)(url, limit=limit, sink=stream, timeout=600, idle=90)
        candidate = temporary if temporary.exists() else path
        length = candidate.stat().st_size
        if not 0 < length <= limit or (size is not None and size != length):
            raise EnvironmentUnsupported("Unexpected package size.")
        actual = await asyncio.to_thread(digest_of, candidate)
        if digest and actual != digest:
            raise EnvironmentUnsupported("Package failed SHA-256 verification.")
        if candidate == temporary:
            temporary.replace(path)
        return path
    finally:
        temporary.unlink(missing_ok=True)


async def send_frame(writer, content, check_owner=None):
    if isinstance(content, int):
        writer.write(f"{-content}\n".encode())
        await writer.drain()
        return
    size = content.stat().st_size if isinstance(content, Path) else len(content)
    writer.write(f"{size}\n".encode())
    stream = content.open("rb") if isinstance(content, Path) else None
    try:
        for offset in range(0, size, 65536):
            if check_owner and offset % (4 << 20) == 0:
                await asyncio.to_thread(check_owner)
            writer.write(stream.read(65536) if stream else content[offset:offset+65536])
            await writer.drain()
        if not size:
            await writer.drain()
    finally:
        if stream:
            stream.close()


class WheelIndex:
    """Expose only normalized project indexes and the exact wheels those indexes advertised."""

    def __init__(self, staging: Path, local: Path | None, check_owner: Callable[[], None] | None = None,
                 *, mirror: bool = False):
        self.index_host = PYPI_MIRROR if mirror else "pypi.org"
        self.file_host = PYPI_MIRROR if mirror else "files.pythonhosted.org"
        self.fetch = None
        self.check_owner = check_owner
        self.staging = staging
        self.remaining = _LIMIT
        self.local = local
        self.sources: dict[str, tuple[str, str]] = {}
        self.selected: dict[str, str] = {}
        self.projects: dict[str, list[str]] = {}
        if local is not None:
            for file in wheel_files(local):
                project, *_ = parse_wheel_filename(file.name)
                if not _WHEEL.fullmatch(file.name):
                    raise EnvironmentUnsupported("Invalid local wheel filename.")
                self.projects.setdefault(project, []).append(file.name)

    async def index(self, project: str) -> bytes:
        if self.local is not None:
            return "".join(f'<a href="/files/{n}">{n}</a>\n' for n in self.projects.get(project, [])).encode()
        index_url = f"https://{self.index_host}/simple/{project}/"
        raw = await (self.fetch or fetch_public_bytes)(
            index_url, limit=16 * 1024**2,
            accept="application/vnd.pypi.simple.v1+json",
        )
        links = []
        for entry in json.loads(raw)["files"]:
            name = entry["filename"]
            if not _WHEEL.fullmatch(name):
                continue
            try:
                package, *_ = parse_wheel_filename(name)
            except ValueError:
                continue
            # TUNA publishes relative links. Validate the resolved origin and path before use.
            url = urljoin(index_url, entry["url"])
            target = urlsplit(url)
            digest = entry["hashes"]["sha256"]
            if (package != project or target.scheme != "https" or target.netloc != self.file_host
                    or not re.fullmatch(r"/packages/[a-f0-9/]+/" + re.escape(name), unquote(target.path))
                    or target.fragment or target.query or not re.fullmatch("[a-f0-9]{64}", digest)):
                raise EnvironmentUnsupported("Untrusted PyPI wheel link.")
            self.sources[name] = (url, digest)
            requires = escape(entry.get("requires-python") or "")
            yanked = ' data-yanked="withdrawn"' if entry.get("yanked") is not False else ""
            links.append(f'<a data-requires-python="{requires}"{yanked} href="/files/{name}#sha256={digest}">{name}</a>\n')
        return "".join(links).encode()

    async def wheel(self, name: str) -> Path:
        path = self.staging / name
        cached = path.exists()
        if self.local is not None:
            project, *_ = parse_wheel_filename(name)
            if name not in self.projects.get(project, []):
                raise EnvironmentUnsupported("Unknown local wheel.")
            url, digest = None, None
        else:
            url, digest = self.sources[name]
        # The live broker meters all transport bytes, including failed responses.
        limit = _LIMIT if self.fetch or cached else self.remaining
        await download_file(path, url, digest, limit, fetch=self.fetch, local=self.local / name if self.local else None)
        if not self.fetch and not cached:
            self.remaining -= path.stat().st_size
        return path

    async def exchange(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        for _ in range(256):
            line = await reader.readline()
            if not line:
                return
            request = json.loads(line)
            if isinstance(request, dict):
                self.selected = request
                return
            if self.check_owner:
                await asyncio.to_thread(self.check_owner)
            path = unquote(request)
            if match := re.fullmatch(r"/simple/([a-z0-9][a-z0-9-]{0,199})/", path):
                content = await self.index(match[1])
            elif path.startswith("/files/") and _WHEEL.fullmatch(path[7:]):
                content = await self.wheel(path[7:])
            else:
                raise EnvironmentUnsupported("Unsupported dependency request.")
            await send_frame(writer, content, self.check_owner)
        raise EnvironmentUnsupported("Dependency request limit exceeded.")

    def freeze(self, target: Path) -> None:
        if not self.selected:
            raise EnvironmentUnsupported("No compatible binary wheels were resolved.")
        for name, digest in self.selected.items():
            if not _WHEEL.fullmatch(name) or digest_of(self.staging / name) != digest:
                raise EnvironmentUnsupported("Selected wheel differs from the verified download.")
        target.mkdir()
        # This is a private copy mounted read-only for the sandbox UID.
        target.chmod(0o755)
        for name in self.selected:
            file = self.staging / name
            file.chmod(0o444)
            file.rename(target / name)


async def resolve_wheels(
    docker: DockerClient, image: str, python: str, requirements: tuple[str, ...],
    target: Path, *, online: bool, local: Path | None, check_owner: Callable[[], None] | None = None,
    mirror: bool = False, spec=None,
) -> None:
    if not online and not local:
        raise EnvironmentUnsupported("No local wheels. Approve PyPI setup or provide compatible offline wheels.")
    name = "reproagent-wheels-" + uuid4().hex
    with TemporaryDirectory(dir=target.parent) as staging:
        try:
            index = WheelIndex(Path(staging), None if online else local, check_owner, mirror=mirror)
            await docker.run(
                "run", "--rm", "-i", "--name", name, "--pull=never", "--network=none", "--read-only",
                "--user=10001:10001", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                "--pids-limit=32", *helper_limits(spec, 768, 1000),
                "--no-healthcheck", "--log-driver=none",
                "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=1024m,mode=1777",
                "--tmpfs", "/wheels:rw,noexec,nosuid,nodev,size=1024m,uid=10001,gid=10001,mode=0700",
                "--entrypoint", python, image, "-I", "-B", "-c", _RESOLVER, *requirements,
                exchange=index.exchange, timeout=1260,
            )
            await asyncio.to_thread(index.freeze, target)
        except BaseException as error:
            await docker.run("rm", "-f", name, check=False, timeout=5)
            if isinstance(error, EnvironmentUnsupported):
                raise
            if isinstance(error, (SandboxError, RunnerError, OSError, ValueError, TypeError, KeyError, TimeoutError)):
                raise EnvironmentUnsupported(
                    "Could not resolve compatible binary wheels. Check package versions, Python and setup permissions."
                ) from error
            raise
