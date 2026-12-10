"""Check local Linux/Docker prerequisites before provisioning an experiment."""

import os
from pathlib import Path
import shutil
import sys

from reproagent.domain.enums import VerificationVerdict
from reproagent.domain.models import EnvironmentSpec
from reproagent.domain.ports import SandboxError

from .docker_client import DockerClient


class EnvironmentUnsupported(SandboxError):
    verdict = VerificationVerdict.ENVIRONMENT_UNSUPPORTED


class HostPreflightChecker:
    def __init__(self, docker: DockerClient, state_dir: Path, *, min_disk_bytes: int = 512 * 1024**2):
        self.docker = docker
        self.state_dir = state_dir
        self.min_disk_bytes = min_disk_bytes

    async def check(self, environment: EnvironmentSpec) -> None:
        if sys.platform != "linux":
            raise EnvironmentUnsupported("Docker sandbox requires Linux or WSL 2.")
        try:
            info = await self.docker.json("info", "--format", "{{json .}}")
        except (SandboxError, TimeoutError) as error:
            raise EnvironmentUnsupported(f"Cannot access the local Docker Engine: {error}") from error
        if info["OSType"] != "linux" or str(info["CgroupVersion"]) != "2":
            raise EnvironmentUnsupported("Docker must run Linux containers with cgroup v2.")
        limits = ("MemoryLimit", "SwapLimit", "CpuCfsQuota", "PidsLimit")
        if not all(info.get(key, False) for key in limits):
            missing = ", ".join(key for key in limits if not info.get(key))
            raise EnvironmentUnsupported(f"Docker cannot enforce required limits: {missing}.")
        if not any("name=seccomp" in option for option in info.get("SecurityOptions", ())):
            raise EnvironmentUnsupported("Docker must provide a seccomp profile.")
        if min(info["NCPU"], len(os.sched_getaffinity(0))) * 1000 < environment.cpu_millicores:
            raise EnvironmentUnsupported("Available CPU capacity is lower than the requested quota.")
        if environment.memory_bytes < 6 * 1024**2:
            raise EnvironmentUnsupported("Docker requires a memory quota of at least 6 MiB.")
        meminfo = Path("/proc/meminfo").read_text().splitlines()
        available = next(int(line.split()[1]) * 1024 for line in meminfo if line.startswith("MemAvailable:"))
        if min(available, info["MemTotal"]) < environment.memory_bytes:
            raise EnvironmentUnsupported("Available memory is lower than the requested quota.")
        docker_root = Path(info["DockerRootDir"])
        try:
            free = min(shutil.disk_usage(self.state_dir).free, shutil.disk_usage(docker_root).free)
        except OSError as error:
            raise EnvironmentUnsupported(
                "Cannot measure free space in the sandbox state directory or Docker data root."
            ) from error
        if free < self.min_disk_bytes:
            raise EnvironmentUnsupported("Insufficient disk space for Docker sandbox preparation.")
