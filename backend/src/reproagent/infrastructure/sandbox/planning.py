"""Bounded local capabilities for research. No model-supplied Docker commands or registry access."""

import asyncio
from dataclasses import dataclass
from pathlib import Path
import re
from typing import Annotated
from uuid import uuid4

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version
from pydantic import Field, TypeAdapter

from reproagent.domain.models import EnvironmentSpec, ExecutionScope
from reproagent.domain.ports import SandboxError

from .docker_client import DockerClient
from .preflight import PYTHON, EnvironmentUnsupported, HostPreflightChecker, registry, wheel_files, wheel_requirements

# Only local experiment images opt in to the fixed, isolated inventory probe.
# Do not enumerate unrelated repositories, pass files, run a user command or import packages.
_PROBE = """
import importlib.metadata as meta
import json
from pathlib import Path
import sys
import sysconfig
pins = [p.name for p in Path('/opt/packages').glob('*==*') if p.is_dir()]
packages = meta.distributions(path=[sysconfig.get_path('purelib')])
installed = [f'{d.name}=={d.version}' for d in packages if d.name]
print(json.dumps([sys.version.split()[0], sorted(pins), sorted(installed)]))
"""
_TAG = re.compile(r"(python|reproagent-[a-z0-9._-]+):[\w.-]{1,128}", re.ASCII)
_Pin = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_.-]{1,80}==[a-zA-Z0-9_.+-]{1,60}$")]
_PROBE_RESULT = TypeAdapter(tuple[Annotated[str, Field(pattern=r"^[0-9]+\.[0-9]+\.[0-9]+$")],
                                  tuple[_Pin, ...], tuple[_Pin, ...]])
_PYTHON = re.compile(r"python:(\d+\.\d+(?:\.\d+)?)(?:-[\w.-]+)?", re.ASCII)


@dataclass(frozen=True)
class Image:
    tag: str
    python: str
    isolated_pins: tuple[str, ...] = ()
    installed: tuple[str, ...] = ()


@dataclass(frozen=True)
class Inventory:
    images: tuple[Image, ...]
    wheels: tuple[str, ...]

    def find(self, reference: str) -> Image | None:
        tag = reference.removeprefix("docker.io/").removeprefix("library/")
        return next((image for image in self.images if image.tag == tag), None)

    def check(self, env: EnvironmentSpec, scope: ExecutionScope, required_pins: tuple[str, ...],
              *, python: str | None = None, offline: bool = False) -> str | None:
        tag = env.base_image.removeprefix("docker.io/").removeprefix("library/")
        host = registry(env.base_image)
        cached = self.find(env.base_image)
        match = _PYTHON.fullmatch(tag)
        if scope.setup_network_hosts and (offline or scope.setup_network_hosts != (host,) or not match):
            return "该方案不能使用所申请的网络权限。请使用可用的本机镜像并清空 setup_network_hosts。"
        if cached:
            version = cached.python
        else:
            if not match:
                return "候选镜像不在可用清单中，且无法按官方 Python 镜像拉取。"
            if offline:
                return "任务要求离线，但候选镜像未缓存。"
            if scope.setup_network_hosts != (host,):
                return f"本机未缓存该镜像，方案也未包含从 {host} 拉取所需的权限。"
            version = match[1]
        for required in (python, env.python_version):
            if required and version != required and not version.startswith(required + "."):
                return f"镜像的 Python 版本与要求的 {required} 不一致。"
        if required_pins:
            missing = set(required_pins).difference(cached.isolated_pins if cached else ())
            if missing:
                return "镜像缺少输入脚本在 /opt/packages 下读取的基线版本：" + "、".join(sorted(missing))
        groups = {}
        for requirement in wheel_requirements(env.dependencies):
            req = Requirement(requirement)
            groups.setdefault(canonicalize_name(req.name), []).append(req.specifier)
        for name, constraints in groups.items():
            pins = {Version(spec.version) for group in constraints for spec in group
                    if spec.operator == "==" and not spec.version.endswith(".*")}
            if len(pins) > 1:
                return f"不能将 {name} 的多个固定版本装入同一环境。预装的独立版本不应列入 dependencies。"
            if not any(pkg == name and all(v in group for group in constraints)
                       for pkg, v in (pin.split("==") for pin in self.wheels)):
                return f"没有满足 {name} 版本要求的离线 wheel。预装包应从 dependencies 中移除。"
        return None


class EnvironmentPlanner:
    def __init__(self, docker: DockerClient, host: HostPreflightChecker, wheelhouse: Path | None):
        self.docker, self.host, self.wheelhouse = docker, host, wheelhouse

    async def inventory(self) -> Inventory:
        result = await self.docker.run("image", "ls", "--filter", "reference=python:*",
                                       "--filter", "reference=reproagent-*:*", "--format",
                                       "{{.Repository}}:{{.Tag}}", timeout=8)
        images = []
        for tag in result.stdout.decode().splitlines()[:16]:
            if not _TAG.fullmatch(tag):
                continue
            try:
                image = await self._inspect(tag)
            except (TimeoutError, SandboxError, ValueError):
                # Removed between ls and inspect, unsupported interpreter or invalid probe output.
                continue
            if image:
                images.append(image)
        wheels = set()
        if self.wheelhouse:
            try:
                for entry in await asyncio.to_thread(wheel_files, self.wheelhouse):
                    name, version, _, _ = parse_wheel_filename(entry.name)
                    wheels.add(f"{name}=={version}")
            except (OSError, ValueError, EnvironmentUnsupported):
                wheels.clear()
        return Inventory(tuple(images), tuple(sorted(wheels)))

    async def _inspect(self, tag: str) -> Image | None:
        meta = await self.docker.json("image", "inspect", "--format", "{{json .}}", tag)
        if (meta["Os"] != "linux" or meta["Config"].get("Volumes")
                or not re.fullmatch(r"sha256:[a-f0-9]{64}", meta["Id"])):
            return None
        if tag.startswith("python:"):
            for item in meta["Config"].get("Env") or ():
                if re.fullmatch(r"PYTHON_VERSION=\d+\.\d+\.\d+", item):
                    return Image(tag, item.split("=")[1])
            return None
        name = "reproagent-inventory-" + uuid4().hex
        try:
            result = await self.docker.run(
                "run", "--rm", "--name", name, "--pull=never", "--network=none", "--read-only",
                "--user=10001:10001", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                "--pids-limit=16", "--memory=96m", "--memory-swap=96m", "--cpus=0.5",
                "--no-healthcheck", "--log-driver=none", "--entrypoint", PYTHON, meta["Id"], "-ISB", "-c", _PROBE,
                timeout=8, limit=16384,
            )
        except (TimeoutError, SandboxError, asyncio.CancelledError):
            await self.docker.run("rm", "-f", name, check=False, timeout=5)
            raise
        return Image(tag, *_PROBE_RESULT.validate_json(result.stdout))
