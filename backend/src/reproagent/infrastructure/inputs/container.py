"""Short-lived input tools. The execution sandbox and its credentials are never mounted."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
from types import SimpleNamespace
from uuid import uuid4

from reproagent.application.verification.replay import INSTALL_CAPS
from reproagent.domain.models import ExperimentPolicy
from reproagent.infrastructure.sandbox.docker_client import DockerClient
from reproagent.infrastructure.sandbox.gateway import PackageBroker
from reproagent.infrastructure.mcp.inputs import redact
from .transport import relay

PYTHON = "/usr/local/bin/python"
_IMAGE = "reproagent-inputs:1"
_DOWNLOAD = Path(__file__).with_name("_download.py").read_text(encoding="utf8")
_RESTORE = """
import pathlib, tarfile, sys, shutil
with tarfile.open(fileobj=sys.stdin.buffer, mode='r|') as stream:
    for f in stream:
        path = pathlib.Path(f.name)
        if not f.isfile() or path.is_absolute() or '..' in path.parts:
            raise ValueError("Invalid input")
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("xb") as out:
            shutil.copyfileobj(stream.extractfile(f), out, 65536)
        path.chmod(0o555 if f.mode & 0o111 else 0o444)
"""


@dataclass(frozen=True)
class Limits:
    cpu_millicores: int = 2000
    memory_bytes: int = 4 * 1024**3
    disk_bytes: int = 20 * 1024**3


def validate_packages(python, system):
    if (len(python) + len(system) > 32
            or any(not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,100}(?:==[A-Za-z0-9_.+!-]{1,80})?", s)
                   for s in python)
            or any(not re.fullmatch("[a-z0-9][a-z0-9+.-]{0,99}", s) for s in system)):
        raise ValueError("仅允许包名或精确 Python 版本，不能指定 URL、路径或安装参数")


class ToolContainer:
    def __init__(self, root, limits, check, charge):
        self.root, self.limits, self.check, self.charge = root, limits, check, charge
        self.docker = DockerClient(root)
        self.name = "repro-input-" + uuid4().hex
        self.image = None
        self.broker = None

    async def exec(self, *args, user="10001:10001", cwd="/work", **kw):
        self.check()
        return await self.docker.run("exec", "-i", "--user", user, "--workdir", cwd, self.name, *args,
                                     timeout=1800, **kw)

    @asynccontextmanager
    async def open(self, install=False):
        self.check()
        info = await self.docker.json("image", "inspect", "--format", "{{json .}}",
                                      os.getenv("REPROAGENT_INPUT_IMAGE", _IMAGE))
        self.image, self.arch = info["Id"], info["Architecture"]
        opts = ("--network=none", "--pull=never", "--pids-limit=96", "--cap-drop=ALL",
                "--security-opt=no-new-privileges", "--log-driver=none",
                "--cpus", str(self.limits.cpu_millicores / 1000),
                "--memory", str(self.limits.memory_bytes), "--memory-swap", str(self.limits.memory_bytes))
        caps = INSTALL_CAPS if install else ("CHOWN",)
        try:
            await self.docker.run(
                "run", "-d", "--rm", "--name", self.name, "--user=0:0", *opts,
                *("--cap-add=" + c for c in caps), "--entrypoint", PYTHON, self.image,
                "-ISB", "-c", "import time; time.sleep(3600)",
            )
            await self.exec(PYTHON, "-ISB", "-c",
                            "import os; os.mkdir('/inputs'); os.mkdir('/outputs'); "
                            "os.chown('/work',10001,10001); os.chown('/outputs',10001,10001)",
                            user="0:0")
            yield self
        finally:
            await self.docker.run("rm", "-fv", self.name, check=False)

    async def guard(self, action, allowance):
        # A separate size sample covers git objects, package installation and scratch files.
        result = asyncio.create_task(action)
        try:
            while not result.done():
                self.check()
                if (await asyncio.wait({result}, timeout=0.75))[0]:
                    break
                size = await self.docker.json("inspect", "--size", "--format", "{{json .SizeRw}}", self.name)
                if type(size) is not int or size < 0 or size > allowance:
                    raise ValueError("材料处理容器已达到磁盘上限或无法计量")
            return await result
        finally:
            if not result.done():
                result.cancel()
            await asyncio.gather(result, return_exceptions=True)

    async def export(self, limit):
        target = self.root / "output.tar"
        with target.open("xb") as f:
            async def save(chunk):
                if chunk.stream == "stdout":
                    if f.tell() + len(chunk.data) > limit:
                        raise ValueError("输出超过剩余磁盘额度")
                    f.write(chunk.data)
            outcome = await self.docker.run("cp", self.name + ":/outputs/.", "-", timeout=1800,
                                            check=False, limit=4096, on_output=save)
        if outcome.code:
            raise ValueError("无法读取材料文件")
        return target

    async def download(self, request, limit, progress):
        options = json.dumps(dict(git=request.git, ref=request.ref, digest=request.digest,
                                  extract=request.extract, limit=limit))
        async def channel(reader, writer):
            await relay(reader, writer, request, self.charge, progress)
        await self.exec(PYTHON, "-ISB", "-c", _DOWNLOAD, options, exchange=channel)
        value = (await self.exec("cat", "/work/result")).stdout.decode()
        if not re.fullmatch("[0-9a-f]{40}" if request.git else "[0-9a-f]{64}", value):
            raise ValueError("未获得有效的来源摘要")
        return value

    async def install(self, python, system):
        validate_packages(python, system)
        if not python and not system:
            return {}
        sources = set(filter(None, os.getenv("REPROAGENT_INPUT_SOURCES", "pypi,debian-bookworm").split(",")))
        if python and "pypi" not in sources or system and "debian-bookworm" not in sources:
            raise ValueError("处理工具所需包源未开放")
        policy = ExperimentPolicy(sources=tuple(sorted(sources)),
                                  max_bytes=min(self.limits.disk_bytes, 8 << 30))
        charge = self.charge

        class MeteredBroker(PackageBroker):
            async def fetch(inner, url, **kwargs):
                await charge()
                return await super().fetch(url, **kwargs)

        broker = MeteredBroker(self.docker, self.image, policy, self.root / "tools", None, self.check, self.arch)
        self.broker = broker
        box = SimpleNamespace(name=self.name, python=PYTHON, channel=None)
        try:
            await broker.start(box)
            if system:
                await self.exec("apt-get", "update", "-o", "APT::Update::Error-Mode=any", user="0:0")
                await self.exec("env", "DEBIAN_FRONTEND=noninteractive", "apt-get", "install", "-qy",
                                "--no-install-recommends", *system, user="0:0")
            if python:
                await self.exec(PYTHON, "-I", "-m", "venv", "--without-pip", "/work/venv")
                await self.exec(PYTHON, "-I", "-m", "pip", "--python", "/work/venv/bin/python",
                                "install", "--no-cache-dir", "--only-binary=:all:", *python)
            return dict(packages=broker.downloads, requests=broker.usage.requests, bytes=broker.usage.size)
        finally:
            if box.channel:
                box.channel.cancel()
                await asyncio.gather(box.channel, return_exceptions=True)
            # Stop every installation process, including the loopback package server.
            await self.docker.run("restart", "-t", "0", self.name)

    async def process(self, archive, language, script, python, system):
        record = await self.install(python, system)
        with archive.open("rb") as f:
            await self.exec(PYTHON, "-ISB", "-c", _RESTORE, user="0:0", cwd="/inputs", data=f)
        py = "/work/venv/bin/python" if python else PYTHON
        args = [py, "-I", "-B", "-c", script] if language == "python" else ["bash", "-eo", "pipefail", "-c", script]
        result = await self.exec("env", "PATH=/work/venv/bin:/usr/local/bin:/usr/bin:/bin", "HOME=/work",
                                 *args, check=False, limit=8192)
        if result.code:
            raise ValueError("处理脚本失败 " + redact(result.stderr.decode(errors="replace"))[-600:])
        for key, stream in (("stdout", result.stdout), ("stderr", result.stderr)):
            if stream:
                record[key] = redact(stream.decode(errors="replace"))[:2048]
        return record
