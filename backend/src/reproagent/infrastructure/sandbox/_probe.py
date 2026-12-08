"""Fixed, dependency-free workload executed only inside the M0 container."""

import difflib
import errno
import json
import os
from pathlib import Path
import socket
import subprocess
import sys


def require(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


def main() -> None:
    # Reject accidental execution on the control host before attempting any writes.
    require(
        os.getuid() == os.geteuid() == os.getgid() == os.getegid() == 10001,
        "The probe must run as sandbox UID/GID 10001.",
    )
    checks = {"non_root": True}
    status = dict(
        line.split(":", 1) for line in Path("/proc/self/status").read_text().splitlines()
    )
    checks["capabilities_dropped"] = all(
        int(status[key].strip(), 16) == 0 for key in ("CapEff", "CapPrm", "CapBnd")
    )
    checks["no_new_privileges"] = status["NoNewPrivs"].strip() == "1"
    checks["seccomp_enabled"] = status["Seccomp"].strip() == "2"

    cgroup = Path("/sys/fs/cgroup")
    limits = {
        name: (cgroup / name).read_text().strip()
        for name in ("memory.max", "memory.swap.max", "pids.max", "cpu.max")
    }
    quota, period = map(int, limits["cpu.max"].split())
    checks["resource_limits"] = (
        int(limits["memory.max"]) == 128 * 1024 * 1024
        and limits["memory.swap.max"] == "0"
        and limits["pids.max"] == "32"
        and quota / period == 0.5
    )

    interfaces = sorted(name for _, name in socket.if_nameindex())
    with socket.socket() as connection:
        connection.settimeout(2)
        try:
            connection.connect(("192.0.2.1", 443))
        except OSError as error:
            checks["network_blocked"] = (
                interfaces == ["lo"] and error.errno == errno.ENETUNREACH
            )
        else:
            checks["network_blocked"] = False

    secret_names = (
        "REPROAGENT_POC_HOST_SECRET", "OPENAI_API_KEY", "ANTHROPIC_API_KEY",
        "GITHUB_TOKEN", "AWS_SECRET_ACCESS_KEY", "HTTP_PROXY", "HTTPS_PROXY",
        "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy",
    )
    checks["credentials_absent"] = all(name not in os.environ for name in secret_names)
    checks["docker_socket_absent"] = not Path("/var/run/docker.sock").exists()
    try:
        Path("/etc/reproagent-poc-write-test").write_text("must fail")
    except OSError as error:
        checks["root_filesystem_readonly"] = error.errno == errno.EROFS
    else:
        checks["root_filesystem_readonly"] = False

    for name, passed in checks.items():
        require(passed, f"Sandbox check failed: {name}")

    workspace = Path("/workspace")
    original = {"answer.py": "print(41)\n", "removed.txt": "baseline\n"}
    for name, content in original.items():
        (workspace / name).write_text(content)
    before = {name: (workspace / name).read_text() for name in original}
    (workspace / "answer.py").write_text("print(42)\n")
    (workspace / "created.txt").write_text("sandbox-only\n")
    (workspace / "removed.txt").unlink()
    after = {path.name: path.read_text() for path in workspace.iterdir()}
    patch = "".join(
        "".join(difflib.unified_diff(
            before.get(name, "").splitlines(keepends=True),
            after.get(name, "").splitlines(keepends=True),
            fromfile=f"a/{name}" if name in before else "/dev/null",
            tofile=f"b/{name}" if name in after else "/dev/null",
        ))
        for name in sorted(before.keys() | after.keys())
    )
    (workspace / "changes.patch").write_text(patch)
    execution = subprocess.run(
        [sys.executable, "-I", str(workspace / "answer.py")],
        capture_output=True, text=True, check=True, timeout=5,
    )
    checks["workspace_and_diff"] = (
        execution.stdout == "42\n" and bool(patch)
        and (workspace / "changes.patch").read_text() == patch
    )
    require(checks["workspace_and_diff"], "Sandbox check failed: workspace_and_diff")
    print(json.dumps({
        "checks": checks,
        "patch": patch,
        "runtime": {
            "python": sys.version.split()[0], "uid": os.getuid(), "gid": os.getgid(),
            "interfaces": interfaces, "cgroup_limits": limits,
            "workload_stdout": execution.stdout,
        },
    }))


if __name__ == "__main__":
    main()
