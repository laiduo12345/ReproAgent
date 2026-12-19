"""M0 fixed-workload Docker PoC. Run with python -m reproagent.infrastructure.sandbox.poc."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import uuid


IMAGE = "docker.m.daocloud.io/library/python:3.12-slim-bookworm"
LABEL = "io.reproagent.sandbox-poc"
PROBE_PATH = Path(__file__).with_name("_probe.py")
OUTPUT_ROOT = Path(__file__).resolve().parents[5] / "var" / "sandbox-poc"
PROBE_CHECKS = {
    "non_root", "capabilities_dropped", "no_new_privileges", "seccomp_enabled",
    "resource_limits", "network_blocked", "credentials_absent",
    "docker_socket_absent", "root_filesystem_readonly", "workspace_and_diff",
}


class SandboxPocError(RuntimeError):
    """An environment, execution, isolation or cleanup check failed."""


def require(condition: bool, message: str) -> None:
    if not condition:
        raise SandboxPocError(message)


class Docker:
    """Local Docker control plane; no caller environment or proxy config is forwarded."""

    def __init__(self, config_dir: str):
        executable = shutil.which("docker")
        if executable is None:
            raise SandboxPocError("Docker CLI is missing; run this PoC in Linux/WSL.")
        self.command = [executable, "--config", config_dir, "--host", "unix:///var/run/docker.sock"]
        self.environment = {
            "PATH": os.defpath,
            "HOME": config_dir,
            # Deliberately present in the host client process, never passed with --env.
            "REPROAGENT_POC_HOST_SECRET": uuid.uuid4().hex,
        }

    def run(
        self, *arguments: str, timeout: float = 30, check: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            [*self.command, *arguments], env=self.environment,
            capture_output=True, text=True, encoding="utf-8", timeout=timeout,
        )
        if check and result.returncode:
            raise SandboxPocError(
                f"Docker {arguments[0]} failed ({result.returncode}): "
                f"{result.stderr.strip() or result.stdout.strip()}"
            )
        return result


def container_arguments(name: str, run_id: str, image_id: str, probe: str) -> list[str]:
    return [
        "create", "--name", name, "--label", f"{LABEL}={run_id}", "--pull", "never",
        "--user", "10001:10001", "--cap-drop=ALL", "--security-opt=no-new-privileges",
        "--cpus", "0.5", "--memory", "128m", "--memory-swap", "128m", "--pids-limit", "32",
        "--network=none", "--read-only", "--ipc", "private", "--restart", "no",
        "--tmpfs", "/workspace:rw,noexec,nosuid,nodev,size=16m,uid=10001,gid=10001,mode=0700",
        "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=8m,mode=1777",
        "--workdir", "/workspace", "--env", "PYTHONDONTWRITEBYTECODE=1",
        "--entrypoint", "python", image_id, "-I", "-c", probe,
    ]


def inspect_isolation(container: dict, image: dict) -> dict:
    host = container["HostConfig"]
    config = container["Config"]
    expected_environment = {
        item.split("=", 1)[0]: item for item in image["Config"]["Env"]
    }
    expected_environment["PYTHONDONTWRITEBYTECODE"] = "PYTHONDONTWRITEBYTECODE=1"
    checks = {
        "configured_non_root": config["User"] == "10001:10001",
        "configured_capabilities": host["CapDrop"] == ["ALL"] and not host["CapAdd"],
        "configured_no_new_privileges": "no-new-privileges" in host["SecurityOpt"],
        "configured_limits": (
            host["NanoCpus"] == 500_000_000 and host["Memory"] == 134_217_728
            and host["MemorySwap"] == 134_217_728 and host["PidsLimit"] == 32
        ),
        "configured_network_none": host["NetworkMode"] == "none" and not host["PortBindings"],
        "configured_readonly": host["ReadonlyRootfs"] is True,
        "no_host_mounts_or_privilege": (
            not host["Privileged"] and not host["Binds"] and not host["Devices"]
            and not host.get("Mounts") and not container["Mounts"]
            and not host["PidMode"] and host["IpcMode"] == "private"
            and set(host["Tmpfs"]) == {"/workspace", "/tmp"}
        ),
        "no_forwarded_environment": sorted(config["Env"]) == sorted(expected_environment.values()),
        "immutable_image": container["Image"] == image["Id"],
    }
    for name, passed in checks.items():
        require(passed, f"Docker configuration check failed: {name}")
    return checks


def run_poc(output_root: Path = OUTPUT_ROOT, *, pull: bool = False, timeout: float = 30) -> dict:
    """Run the fixed experiment and persist evidence, including on failure."""
    run_id = uuid.uuid4().hex
    name = f"reproagent-poc-{run_id}"
    output = output_root / run_id
    output.mkdir(parents=True, exist_ok=False)
    report = {
        "run_id": run_id, "container_name": name, "status": "failed",
        "started_at": datetime.now(timezone.utc).isoformat(),
        "image_reference": IMAGE, "checks": {}, "cleanup": {"verified": False},
    }
    failure = None
    try:
        require(sys.platform == "linux", "Use Linux/WSL with a local Docker Engine.")
        with tempfile.TemporaryDirectory(prefix="reproagent-poc-docker-") as config_dir:
            docker = Docker(config_dir)
            creation_attempted = False
            try:
                info = json.loads(docker.run("info", "--format", "{{json .}}").stdout)
                require(info["OSType"] == "linux", "Docker must run Linux containers.")
                require(info["CgroupVersion"] == "2", "This M0 probe requires cgroup v2.")
                report["host"] = {key: info[key] for key in ("ServerVersion", "OSType", "CgroupVersion")}
                if pull:
                    # Preparation only downloads a fixed public official image. No workload is online.
                    docker.run("pull", IMAGE, timeout=300)
                image_result = docker.run("image", "inspect", IMAGE, check=False)
                require(image_result.returncode == 0, "Python image unavailable; prepare it with --pull first.")
                image = json.loads(image_result.stdout)[0]
                report["image_id"] = image["Id"]
                report["image_digests"] = image.get("RepoDigests", [])
                probe = PROBE_PATH.read_text(encoding="utf-8")
                creation_attempted = True  # A timed-out create may already have created a container.
                docker.run(*container_arguments(name, run_id, image["Id"], probe))
                container = json.loads(docker.run("inspect", name).stdout)[0]
                report["checks"].update(inspect_isolation(container, image))
                result = docker.run("start", "--attach", name, timeout=timeout)
                state = json.loads(docker.run("inspect", name).stdout)[0]["State"]
                require(
                    state["Status"] == "exited" and state["ExitCode"] == 0 and not state["OOMKilled"],
                    f"Workload failed: exit={state['ExitCode']}, oom_killed={state['OOMKilled']}; "
                    f"{result.stderr.strip()}",
                )
                evidence = json.loads(result.stdout)
                checks = evidence["checks"]
                require(set(checks) == PROBE_CHECKS, "Incomplete runtime isolation evidence.")
                require(all(value is True for value in checks.values()), "Runtime isolation checks failed.")
                require(bool(evidence["patch"]), "Workload did not export a patch.")
                report["checks"].update(checks)
                report["runtime"] = evidence["runtime"]
                (output / "changes.patch").write_text(evidence["patch"], encoding="utf-8")
            except (Exception, KeyboardInterrupt) as error:
                failure = error
            finally:
                try:
                    if creation_attempted:
                        containers = docker.run(
                            "ps", "--all", "--quiet", "--filter", f"label={LABEL}={run_id}",
                        ).stdout.split()
                        for container_id in containers:
                            docker.run("rm", "--force", "--volumes", container_id)
                        remaining = docker.run(
                            "ps", "--all", "--quiet", "--filter", f"label={LABEL}={run_id}",
                        ).stdout.strip()
                        require(not remaining, "PoC containers remain after cleanup.")
                    report["cleanup"]["verified"] = True
                except (Exception, KeyboardInterrupt) as error:
                    report["cleanup"]["error"] = str(error)
                    if failure is None:
                        failure = error
        if failure is not None:
            raise failure
        report["status"] = "passed"
    except (Exception, KeyboardInterrupt) as error:
        if isinstance(error, subprocess.TimeoutExpired):
            report["error"] = f"Docker operation timed out after {error.timeout} seconds."
        elif isinstance(error, KeyboardInterrupt):
            report["error"] = "Interrupted by user."
        else:
            report["error"] = str(error)
        raise SandboxPocError(f"{report['error']} Evidence: {output / 'result.json'}") from error
    finally:
        report["finished_at"] = datetime.now(timezone.utc).isoformat()
        (output / "result.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8",
        )
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--pull", action="store_true", help="Prepare the fixed official Python image (network access).")
    arguments = parser.parse_args()
    try:
        result = run_poc(pull=arguments.pull)
    except SandboxPocError as error:
        print(str(error), file=sys.stderr)
        return 1
    print(f"PASS: {len(result['checks'])} checks; containers removed.")
    print(f"Evidence: {OUTPUT_ROOT / result['run_id']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
