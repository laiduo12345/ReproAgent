"""Portable release manifest, offline image import and platform diagnostics."""
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from ..infrastructure.sandbox.bundled import PYTHON_TAG

INPUT_TAG = "reproagent-inputs:1"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def files(root):
    for top in ("runtime", "web", "tools", "images.tar.gz", "reproagent"):
        path = root / top
        for item in sorted(path.rglob("*")) if path.is_dir() else (path,):
            name = item.relative_to(root).as_posix()
            if item.is_symlink():
                if not item.resolve(strict=True).is_relative_to(root):
                    raise ValueError(f"发行包链接越界 {name}")
                yield name, "link:" + os.readlink(item)
            elif item.is_file():
                yield name, digest(item)
            elif not item.is_dir():
                raise ValueError(f"发行文件缺失 {name}")


def verify(root, expected_key=None):
    key = (root / "release.pub").read_text().strip()
    if expected_key and key != expected_key:
        raise ValueError("发行签名与已安装版本不一致")
    raw = (root / "release.json").read_bytes()
    Ed25519PublicKey.from_public_bytes(bytes.fromhex(key)).verify((root / "release.sig").read_bytes(), raw)
    spec = json.loads(raw)
    if (spec["format"] != 1 or spec["arch"] != platform.machine() or sys.platform != "linux"
            or not re.fullmatch(r"\d+\.\d+\.\d+", spec["version"])):
        raise ValueError("发行格式、版本或平台不兼容")
    actual = dict(files(root))
    for name in actual.keys() | spec["files"].keys():
        if actual.get(name) != spec["files"].get(name):
            raise ValueError(f"发行包校验失败 {name}")
    if set(spec["images"]) != {INPUT_TAG, PYTHON_TAG}:
        raise ValueError("镜像清单缺失")
    for image in spec["images"].values():
        if not re.fullmatch(r"sha256:[0-9a-f]{64}", image["id"]) or not re.fullmatch(
                r"reproagent-release/(inputs|python):[a-f0-9]{16}", image["alias"]):
            raise ValueError("镜像标识无效")
    return spec


def docker(*args, required=True, timeout=35):
    with TemporaryDirectory() as temp:
        proc = subprocess.run(["docker", "--config", temp, "-H", "unix:///var/run/docker.sock", *args],
                              text=True, capture_output=True, timeout=timeout, stdin=subprocess.DEVNULL)
        if proc.returncode:
            if required:
                raise RuntimeError(f"Docker {args[0]} 失败，请检查本机引擎、权限、磁盘与 WSL 集成。")
            return None
        return proc.stdout.strip()


def image_id(name):
    return docker("image", "inspect", "--format", "{{.Id}}", name, required=False)


def engine():
    if not shutil.which("docker") or not Path("/var/run/docker.sock").is_socket():
        raise RuntimeError("需要本机 Linux Docker CLI 与 /var/run/docker.sock，请检查 Docker 和 WSL 集成。")
    info = json.loads(docker("info", "--format", "{{json .}}"))
    if info["OSType"] != "linux" or str(info["CgroupVersion"]) != "2":
        raise RuntimeError("请启用 Linux 容器和 cgroup v2。")
    missing = [s for s in ("MemoryLimit", "SwapLimit", "CpuCfsQuota", "PidsLimit") if not info.get(s)]
    if missing:
        raise RuntimeError("Docker 未启用必要的资源限制 " + ", ".join(missing))
    return info


def images(root, spec):
    engine()
    missing = False
    for image in spec["images"].values():
        current = image_id(image["alias"])
        if current and current != image["id"]:
            raise RuntimeError(f"发行镜像标签冲突，未覆盖 {image['alias']}")
        missing |= current is None
    if missing:
        print("正在导入随包 Docker 镜像…", flush=True)
        docker("image", "load", "--input", str(root / "images.tar.gz"), timeout=600)
    for tag, image in spec["images"].items():
        if image_id(image["alias"]) != image["id"]:
            raise RuntimeError(f"镜像导入校验失败 {tag}")
        command = ("git --version && curl --version && python --version"
                   if tag == INPUT_TAG else "python -ISB -c 'import sys; assert sys.version_info[:2] == (3,12)'")
        docker("run", "--rm", "--network=none", "--pull=never", "--read-only", "--cap-drop=ALL",
               "--memory=128m", "--cpus=0.5", "--pids-limit=32", "--entrypoint=/bin/sh", image["id"], "-c", command)
    subprocess.run([root / "tools/git", "--version"], check=True, timeout=10, stdout=subprocess.DEVNULL)


def capacity(home):
    from ..infrastructure.sandbox.preflight import _docker_free_bytes, supports_layer_quota
    info = engine()
    docker_root = Path(info["DockerRootDir"])
    system = info["OperatingSystem"]
    disk = _docker_free_bytes(docker_root, system)
    state = shutil.disk_usage(home).free
    return {"cpu": info["NCPU"], "memory_MiB": info["MemTotal"] >> 20, "state_MiB": state >> 20,
            "docker_MiB": disk >> 20, "disk_mode": "强制限制" if supports_layer_quota(
                info["Driver"], system, docker_root) else "监控并停止",
            "cgroup": info["CgroupVersion"], "seccomp": any("seccomp" in s for s in info.get("SecurityOptions", []))}
