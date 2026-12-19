"""Serve a constrained PyPI mirror to pip over Docker stdio, and freeze only its selections."""

import asyncio
from collections.abc import Callable
from hashlib import sha256
from html import escape
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urljoin, urlsplit
from uuid import uuid4

from packaging.utils import parse_wheel_filename

from reproagent.domain.ports import RunnerError, SandboxError
from reproagent.infrastructure.search.public import fetch_public_bytes

from .docker_client import DockerClient
from .preflight import PYPI_MIRROR, EnvironmentUnsupported, wheel_files

_RESOLVER = Path(__file__).with_name("_download.py").read_text(encoding="utf-8")
_LIMIT = 256 * 1024**2
_WHEEL = re.compile(r"[a-zA-Z0-9_.+-]{1,248}\.whl")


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

    async def wheel(self, name: str) -> bytes:
        path = self.staging / name
        if path.exists():
            return path.read_bytes()
        if self.local is not None:
            project, *_ = parse_wheel_filename(name)
            if name not in self.projects.get(project, []):
                raise EnvironmentUnsupported("Unknown local wheel.")
            content = (self.local / name).read_bytes()
        else:
            url, digest = self.sources[name]
            content = await (self.fetch or fetch_public_bytes)(url, limit=self.remaining)
            if sha256(content).hexdigest() != digest:
                raise EnvironmentUnsupported("PyPI wheel failed SHA-256 verification.")
        self.remaining -= len(content)
        if self.remaining < 0:
            raise EnvironmentUnsupported("Wheel download exceeds 256 MiB.")
        path.write_bytes(content)
        return content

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
            writer.write(f"{len(content)}\n".encode())
            for offset in range(0, len(content), 65536):
                writer.write(content[offset:offset+65536])
                await writer.drain()
        raise EnvironmentUnsupported("Dependency request limit exceeded.")

    def freeze(self, target: Path) -> None:
        if not self.selected:
            raise EnvironmentUnsupported("No compatible binary wheels were resolved.")
        for name, digest in self.selected.items():
            if not _WHEEL.fullmatch(name) or sha256((self.staging / name).read_bytes()).hexdigest() != digest:
                raise EnvironmentUnsupported("Selected wheel differs from the verified download.")
        target.mkdir(mode=0o755)
        for name in self.selected:
            file = self.staging / name
            file.chmod(0o444)
            file.rename(target / name)


async def resolve_wheels(
    docker: DockerClient, image: str, python: str, requirements: tuple[str, ...],
    target: Path, *, online: bool, local: Path | None, check_owner: Callable[[], None] | None = None,
    mirror: bool = False,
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
                "--pids-limit=32", "--memory=768m", "--memory-swap=768m", "--cpus=1",
                "--no-healthcheck", "--log-driver=none",
                "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=320m,mode=1777",
                "--tmpfs", "/wheels:rw,noexec,nosuid,nodev,size=256m,uid=10001,gid=10001,mode=0700",
                "--entrypoint", python, image, "-I", "-B", "-c", _RESOLVER, *requirements,
                exchange=index.exchange, timeout=165,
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
