"""Bounded local capabilities for research. No model-supplied Docker commands or registry access."""

import asyncio
from dataclasses import dataclass
from os import getenv
from pathlib import Path
import re
from typing import Annotated
from uuid import uuid4

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name, parse_wheel_filename
from packaging.version import Version
from pydantic import BaseModel, Field, TypeAdapter

from reproagent.domain.models import EnvironmentSpec, ExecutionScope
from reproagent.domain.ports import SandboxError

from .docker_client import DockerClient
from .preflight import (
    PYTHON_PATH, SYSTEM_PATH, EnvironmentUnsupported, HostPreflightChecker, permits_pypi, registry,
    wheel_files, wheel_requirements,
)

# Only local experiment images opt in to the fixed, isolated inventory probe.
# Do not enumerate unrelated repositories, pass files, run a user command or import packages.
_PROBE = """
import importlib.metadata as meta
import json
import sys
import sysconfig
import os
paths = {sysconfig.get_path(kind) for kind in ('purelib', 'platlib')}
installed = {f'{d.name}=={d.version}' for d in meta.distributions(path=paths) if d.name}
print(json.dumps([sys.version.split()[0], sorted(installed), os.path.realpath(sys.executable)]))
"""
_TAG = re.compile(r"[a-z0-9][a-z0-9._/:-]{0,254}:[\w][\w.-]{0,127}", re.ASCII)
_PREFIX = re.compile(r"[a-z0-9][a-z0-9._/:-]{0,254}")
_Pin = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_.-]{1,80}==[a-zA-Z0-9_.+-]{1,60}$")]
_PROBE_RESULT = TypeAdapter(tuple[Annotated[str, Field(pattern=r"^3\.[0-9]+\.[0-9]+$")],
                                  tuple[_Pin, ...], str])
OFFICIAL_PYTHON = re.compile(r"(?:docker\.io/)?(?:library/)?python:(\d+\.\d+(?:\.\d+)?)(?:-[\w.-]+)?", re.ASCII)


class _Capabilities(BaseModel, extra="forbid"):
    isolated_pins: tuple[_Pin, ...] = Field(default=(), max_length=128)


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
        return next((image for image in self.images if image.tag in {reference, tag}), None)

    def check(self, env: EnvironmentSpec, scope: ExecutionScope,
              *, python: str | None = None, offline: bool = False) -> str | None:
        host = registry(env.base_image)
        cached = self.find(env.base_image)
        match = OFFICIAL_PYTHON.fullmatch(env.base_image)
        hosts = scope.setup_network_hosts
        if hosts and offline:
            return "任务要求离线，请清空 setup_network_hosts。"
        try:
            online = permits_pypi(hosts, env.dependencies)
        except EnvironmentUnsupported as error:
            return str(error)
        if "docker.io" in hosts and not match:
            return "仅允许申请拉取官方 Python 镜像。"
        if cached:
            version = cached.python
        else:
            if not match:
                return "候选镜像不在可用清单中，且无法按官方 Python 镜像拉取。"
            if offline:
                return "任务要求离线，但候选镜像未缓存。"
            if host not in hosts:
                return f"本机未缓存该镜像，方案也未包含从 {host} 拉取所需的权限。"
            version = match[1]
        for required in (python, env.python_version):
            if required and version != required and not version.startswith(required + "."):
                return f"镜像的 Python 版本与要求的 {required} 不一致。"
        groups = {}
        for requirement in wheel_requirements(env.dependencies):
            req = Requirement(requirement)
            groups.setdefault(canonicalize_name(req.name), []).append(req.specifier)
        for name, constraints in groups.items():
            pins = {Version(spec.version) for group in constraints for spec in group
                    if spec.operator == "==" and not spec.version.endswith(".*")}
            if len(pins) > 1:
                return f"不能将 {name} 的多个固定版本装入同一环境。预装的独立版本不应列入 dependencies。"
            if not online and not any(
                pkg == name and all(v in group for group in constraints)
                for pkg, v in (pin.split("==") for pin in self.wheels)
            ):
                return f"没有满足 {name} 版本要求的离线 wheel。预装包应从 dependencies 中移除。允许联网准备时可申请 pypi.org 和 files.pythonhosted.org。"
        return None


async def probe_python(docker: DockerClient, image: str) -> tuple[str, tuple[str, ...], str]:
    """Run a fixed probe without volumes, user data, image entrypoint or a writable PATH."""
    for command in ("python3", "python"):
        name = "reproagent-inventory-" + uuid4().hex
        try:
            result = await docker.run(
                "run", "--rm", "--name", name, "--pull=never", "--network=none", "--read-only",
                "--user=10001:10001", "--cap-drop=ALL", "--security-opt=no-new-privileges",
                "--pids-limit=16", "--memory=96m", "--memory-swap=96m", "--cpus=0.5",
                "--no-healthcheck", "--log-driver=none", "--env", f"PATH={SYSTEM_PATH}",
                "--entrypoint", command, image, "-ISB", "-c", _PROBE,
                timeout=8, limit=65536, check=False,
            )
        except (TimeoutError, SandboxError, asyncio.CancelledError):
            await docker.run("rm", "-f", name, check=False, timeout=5)
            raise
        if result.code or result.truncated:
            continue
        try:
            version, installed, path = _PROBE_RESULT.validate_json(result.stdout)
        except ValueError:
            break
        if PYTHON_PATH.fullmatch(path):
            return version, installed, path
        break
    raise EnvironmentUnsupported("Expected Python 3 in a read-only system directory.")


class EnvironmentPlanner:
    def __init__(self, docker: DockerClient, host: HostPreflightChecker, wheelhouse: Path | None):
        self.docker, self.host, self.wheelhouse = docker, host, wheelhouse

    async def inventory(self) -> Inventory:
        prefixes = tuple(p.strip() for p in getenv(
            "REPROAGENT_IMAGE_PREFIXES", "python:,reproagent-",
        ).split(",") if p.strip())
        if any(not _PREFIX.fullmatch(p) for p in prefixes):
            raise SandboxError("Invalid experiment image prefix")
        # Different Docker filter kinds intersect. Query them separately for a union.
        tags = {}
        filters = [("--filter", "label=io.reproagent.image=true")]
        if prefixes:
            filters.append(tuple(arg for p in prefixes for arg in (
                "--filter", "reference=" + p + ("*" if ":" in p.split("/")[-1] else "*:*"),
            )))
        for selection in filters:
            result = await self.docker.run("image", "ls", *selection, "--format", "{{.Repository}}:{{.Tag}}", timeout=8)
            for tag in result.stdout.decode().splitlines():
                if _TAG.fullmatch(tag):
                    tags.setdefault(tag, None)
        images = []
        for tag in list(tags)[:16]:
            try:
                image = await self._inspect(tag, prefixes)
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

    async def _inspect(self, tag: str, prefixes: tuple[str, ...]) -> Image | None:
        meta = await self.docker.json("image", "inspect", "--format", "{{json .}}", tag)
        if (meta["Os"] != "linux" or meta["Config"].get("Volumes")
                or not re.fullmatch(r"sha256:[a-f0-9]{64}", meta["Id"])):
            return None
        labels = meta["Config"].get("Labels") or {}
        if not tag.startswith(prefixes) and labels.get("io.reproagent.image") != "true":
            return None
        # Only expose validated package metadata. Never forward arbitrary labels or Env.
        capabilities = _Capabilities.model_validate_json(labels.get("io.reproagent.capabilities", "{}"))
        python, installed, _ = await probe_python(self.docker, meta["Id"])
        return Image(tag, python, capabilities.isolated_pins, installed)
