"""Replay an extracted experiment using Python's standard library, local Docker and Git."""

from contextlib import contextmanager
from hashlib import file_digest, sha256
from io import BytesIO
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import subprocess
import tarfile
from tempfile import TemporaryDirectory, TemporaryFile
from time import monotonic
from uuid import uuid4


# The sentinel distinguishes control commands from user commands using the dependency venv.
PYTHON = object()
DOCKER = ("docker", "--host", "unix:///var/run/docker.sock")
STAGES = ("environment_setup", "baseline_reproduction", "fix_verification")
VERIFY_MOUNT = """
import hashlib, json, os, sys
from pathlib import Path
for name, expected in json.loads(sys.argv[1]).items():
    path = Path("/oracle") / name
    if not os.statvfs(path).f_flag & os.ST_RDONLY:
        raise SystemExit("Oracle mount is writable")
    digest = hashlib.sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(65536), b""):
            digest.update(block)
    if digest.hexdigest() != expected:
        raise SystemExit("Frozen Oracle file changed")
"""


# Shared by the worker and the standalone replay. Only the control plane assembles this stream.
INSTALL_CAPS = ("CHOWN", "SETUID", "SETGID", "FOWNER", "DAC_OVERRIDE", "FSETID")
INSTALL = r"""
import hashlib, importlib.metadata, json, os, pathlib, re, subprocess, sys, tempfile
params = json.loads(sys.argv[1])
if sys.version.split()[0] != params["version"]:
    raise ValueError("Interpreter drift")
def run(*cmd):
    subprocess.run(cmd, check=True, stdin=subprocess.DEVNULL, env=dict(os.environ, DEBIAN_FRONTEND="noninteractive"))
with tempfile.TemporaryDirectory(dir="/var/tmp") as tmp:
    wheels, system = [], []
    for name, size, digest in params["files"]:
        file = pathlib.Path(tmp) / name
        h = hashlib.sha256()
        with file.open("xb") as output:
            while size:
                block = sys.stdin.buffer.read(min(size, 65536))
                if not block:
                    raise EOFError()
                h.update(block)
                output.write(block)
                size -= len(block)
        if h.hexdigest() != digest:
            raise ValueError("Unexpected dependency bytes")
        (wheels if name.endswith('.whl') else system).append(str(file))
    if system:
        run("/usr/bin/dpkg", "--unpack", *system)
        run("/usr/bin/dpkg", "--configure", "-a")
    run(sys.executable, "-I", "-m", "venv", *([] if params["experiment"] else ["--without-pip"]), "/deps")
    if wheels:
        run(sys.executable, "-I", "-m", "pip", "--isolated", "--disable-pip-version-check",
            "--python", "/deps/bin/python", "install", "--no-index", "--no-cache-dir",
            "--only-binary=:all:", "--no-deps", *wheels)
    # Inspect metadata from the clean image without running venv startup hooks.
    site_dir = f"/deps/lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages"
    installed = {re.sub(r"[-_.]+", "-", d.name.lower()): d.version
                 for d in importlib.metadata.distributions(path=[site_dir]) if d.name}
    if system:
        rows = subprocess.check_output(["dpkg-query", "-W", "-f=" + "$" + "{Package}\t" + "$" +
                                      "{Version}\t" + "$" + "{db:Status-Status}\n"], text=True)
        debs = dict(row.split("\t")[:2] for row in rows.splitlines() if row.endswith("\tinstalled"))
    for name, version, kind in params["packages"]:
        if (installed if kind == "whl" else debs).get(name) != version:
            raise ValueError("Installed package differs from the lock")
"""


def installation(lock, directory, *, experiment=False, data=None):
    files = []
    if data is None:
        data = TemporaryFile()
    try:
        for item in lock["files"]:
            name = item["filename"]
            if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_.+%~-]{0,245}\.(whl|deb)", name):
                raise ValueError("Invalid locked package name")
            digest, start = sha256(), data.tell()
            with (directory / name).open("rb") as stream:
                while chunk := stream.read(65536):
                    digest.update(chunk)
                    data.write(chunk)
            if digest.hexdigest() != item["sha256"]:
                raise ValueError("Package content changed")
            files.append((name, data.tell() - start, item["sha256"]))
        packages = [(item["name"], item["version"], item["filename"][-3:]) for item in lock["files"]]
        data.seek(0)
        return json.dumps(dict(files=files, packages=packages, experiment=experiment,
                               version=lock["version"])), data
    except BaseException:
        data.close()
        raise


def variable_args(pairs):
    args = []
    for name, value in pairs:
        if (not re.fullmatch(r"[A-Z][A-Z0-9_]{0,63}", name) or "\0" in value or len(value) > 2048
                or name.startswith(("LD_", "PYTHON", "PIP_", "DYLD_", "BASH", "GIT_", "GCONV", "LC_"))
                or name in {"PATH", "HOME", "SHELL", "TMPDIR", "ENV", "LANG", "VIRTUAL_ENV", "IFS"}):
            raise ValueError("Invalid environment variable")
        args.extend(("--env", f"{name}={value}"))
    return args


def oracle_argv(script: str, phase: str, *, isolated=False) -> tuple[str, ...]:
    if isolated:
        # Use the image interpreter through the clean venv, skipping .pth and sitecustomize.
        launch = (
            "import sys,runpy\n"
            "sys.path.append(f'/deps/lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages')\n"
            "sys.argv=sys.argv[1:]\n"
            "runpy.run_path(sys.argv[0], run_name='__main__')"
        )
        return "python", "-ISB", "-c", launch, script, phase
    # Limit OpenBLAS threads throughout the process tree sharing the container PID limit.
    launch = (
        "import os, sys\n"
        "os.environ['OPENBLAS_NUM_THREADS'] = '1'\n"
        "os.execv(sys.executable, [sys.executable, '-I', '-B', *sys.argv[1:]])"
    )
    return "python", "-I", "-B", "-c", launch, script, phase


def open_snapshot(raw):
    if isinstance(raw, Path):
        return tarfile.open(raw, "r:")
    return tarfile.open(fileobj=BytesIO(raw), mode="r:")


def changed_files(original, candidate):
    def inventory(raw):
        with open_snapshot(raw) as archive:
            return {str(relative(item.name)): (item.mode & 0o111, file_digest(archive.extractfile(item), "sha256").digest())
                    for item in archive if item.isfile()}
    left, right = inventory(original), inventory(candidate)
    return sorted(path for path in left.keys() | right.keys() if left.get(path) != right.get(path))


def encode_value(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def comparison(name, expected, actual):
    left, right = encode_value(expected), encode_value(actual)
    return {"id": name, "passed": left == right, "expected": left, "observed": right}


def system_checks(baseline, candidate, target, paths):
    def key(name):
        return re.sub(r"[-_.]+", "-", name.lower())

    def pins(lock):
        return {key(item["name"]): item["version"] for item in lock["files"]}

    before, after = pins(baseline), pins(candidate)
    fixed = {key(k): v for k, v in (s.split("==") for s in baseline["fixed"])}
    fields = ("image_digest", "interpreter", "version", "architecture", "fixed")
    checks = [comparison("system.runtime", {k: baseline[k] for k in fields},
                         {k: candidate[k] for k in fields}),
              comparison("system.fixed", fixed, {k: after.get(k) for k in fixed})]
    required = {key(k): v for k, v in (s.split("==") for s in target["dependencies"])}
    required.update({key(k): None for k in target["remove_dependencies"]})
    direct = {key(item["name"]) for lock in (baseline, candidate) for item in lock["files"] if item["direct"]}
    changed = {k: after.get(k) for k in before.keys() | after.keys()
               if before.get(k) != after.get(k) and (not required or k in direct or k in required)}
    original, actual = dict(baseline["variables"]), dict(candidate["variables"])
    settings = {k: actual.get(k) for k in original.keys() | actual.keys() if original.get(k) != actual.get(k)}
    checks.extend([comparison("system.files", sorted(target["files"]), sorted(paths)),
                   comparison("system.dependencies", required, changed),
                   comparison("system.variables", dict(target["variables"]), settings)])
    return checks


def trigger_check(failure, step, code, stdout, stderr):
    return comparison("system.trigger", {"step": failure["step"], "exit": 0, "feature": False},
                      {"step": step, "exit": code, "feature": contains_feature(failure, stdout, stderr)})


def rule_argv(name):
    # Separate processes and separate workspaces. The input for expected() never contains a repair.
    code = """
import json, runpy, sys
sys.path.append(f'/deps/lib/python{sys.version_info.major}.{sys.version_info.minor}/site-packages')
name = sys.argv[1]
args = []
if name == "observed":
    with open("/oracle/trigger.json", encoding="utf-8") as stream:
        result = json.load(stream)
    args = [result["stdout"], result["stderr"]]
func = runpy.run_path("/oracle/" + name + ".py")[name]
print(json.dumps(func(*args), ensure_ascii=False, allow_nan=False))
"""
    return "python", "-ISB", "-c", code, name


def rule_values(output, count):
    values = json.loads(output)
    if not isinstance(values, list) or len(values) != count:
        raise ValueError(f"Expected a list with {count} values.")
    encode_value(values).encode()
    return values


def result_signature(result):
    return {
        "verdict": result["verdict"],
        **{
            name: {
                "status": result[name]["status"],
                "assertions": [
                    {
                        "id": item["assertion_id"], "passed": item["passed"],
                        "expected": item.get("expected"), "observed": item.get("observed"),
                    }
                    for item in result[name]["assertions"]
                ],
            }
            for name in STAGES
        },
    }


def verified(path, digest, size=None):
    if not re.fullmatch(r"[a-f0-9]{64}", digest) or path.is_symlink() or not path.is_file():
        raise ValueError(f"Missing or invalid replay input: {path.name}")
    actual = sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            actual.update(block)
    if actual.hexdigest() != digest or (size is not None and path.stat().st_size != size):
        raise ValueError(f"Replay input does not match its recorded digest: {path.name}")
    return path


def json_value(path):
    return json.loads(path.read_bytes())


def relative(name):
    if (
        any(part in {"", ".", "..", ".git"} for part in name.split("/"))
        or any(char in name for char in ("\\", ":", "\0"))
    ):
        raise ValueError("Expected a safe relative replay path.")
    return PurePosixPath(name)


def host_command(argv, *, cwd=None, timeout=30, check=True, data=None, output=None):
    if isinstance(data, Path):
        with data.open("rb") as stream:
            return host_command(argv, cwd=cwd, timeout=timeout, check=check, data=stream, output=output)
    if argv[0] == "git" and os.environ.get("REPROAGENT_GIT"):
        argv = (os.environ["REPROAGENT_GIT"], *argv[1:])
    if argv[0] == "docker" and os.environ.get("REPROAGENT_DISTRIBUTION"):
        argv = (shutil.which("docker") or "docker", *argv[1:])
    env = {"PATH": os.defpath, "LC_ALL": "C", "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull}
    result = subprocess.run(
        argv, cwd=cwd, env=env, stdout=output or subprocess.PIPE, stderr=subprocess.PIPE, timeout=timeout,
        **({"stdin": data} if hasattr(data, "fileno") else {"input": data}),
    )
    if check and result.returncode:
        message = result.stderr.decode("utf-8", "replace").strip()
        operation = argv[len(DOCKER)] if argv[:len(DOCKER)] == DOCKER else argv[1]
        raise RuntimeError(f"{argv[0]} {operation} failed: {message}")
    return result


def image_for(root, manifest):
    identity = manifest["image_digest"]
    image = f"sha256:{identity}" if identity else manifest["environment_spec"]["base_image"]
    if not image or image.startswith("-"):
        raise ValueError("Missing Docker image identity.")
    packed = manifest["image_archive_sha256"]
    image_archive = verified(root / "image.tar", packed) if packed else None
    local = host_command((*DOCKER, "image", "inspect", image), check=False)
    if local.returncode and image_archive:
        host_command((*DOCKER, "image", "load", "--input", str(image_archive)), timeout=300)
        local = host_command((*DOCKER, "image", "inspect", image))
    if local.returncode:
        raise RuntimeError("Load the recorded image into the local Docker Engine before replay.")
    inspected = json.loads(local.stdout)[0]
    if inspected["Config"].get("Volumes") or (identity and inspected["Id"] != image):
        raise RuntimeError("Image digest or volume configuration differs from the recorded environment.")
    return inspected["Id"]


def bind(source, target):
    # Paths here are under the private temporary directory, outside the extracted bundle.
    return f"type=bind,source={source},target={target},readonly,bind-recursive=disabled"


@contextmanager
def sandbox(private, image, environment, lock=None, *, expose=True, hidden=()):
    python = lock["interpreter"] if lock else "python"
    if lock and not re.fullmatch(r"/(?:usr/local/bin|usr/bin|bin)/python(?:3(?:\.\d+)?)?", python):
        raise ValueError("Invalid system interpreter path.")
    name = f"reproagent-replay-{uuid4().hex}"
    memory = str(environment["memory_bytes"])
    args = [
        "create", "--name", name, "--label", "io.reproagent.sandbox=replay", "--pull=never",
        "--user=10001:10001", "--cap-drop=ALL", "--security-opt=no-new-privileges",
        "--network=none", "--ipc=private", "--cgroupns=private", "--read-only",
        "--pids-limit=128", "--memory", memory, "--memory-swap", memory,
        "--cpus", f"{environment['cpu_millicores'] / 1000:.3f}",
        "--tmpfs", "/tmp:rw,noexec,nosuid,nodev,size=16m,mode=1777",
        "--tmpfs", "/workspace:rw,noexec,nosuid,nodev,size=64m,uid=10001,gid=10001,mode=0700",
        "--mount", bind(private / "oracle", "/oracle"),
        "--workdir", "/workspace", "--no-healthcheck", "--entrypoint", python,
    ]
    v2 = bool(lock and "files" in lock)
    if v2:
        if image != "sha256:" + lock["image_digest"]:
            raise ValueError("Locked image differs from replay image.")
        pending = private / name
        pending.mkdir()
        pending.chmod(0o755)
        args[args.index("--mount") + 1] = bind(pending, "/oracle")
        args.remove("--read-only")
        args.extend("--cap-add=" + c for c in INSTALL_CAPS)
        args.extend(("--env", "OPENBLAS_NUM_THREADS=1", "--env", "PYTHONDONTWRITEBYTECODE=1"))
    requirements = [] if v2 else environment["dependencies"]
    if requirements:
        args.extend((
            "--mount", bind(private / "wheels", "/wheels"),
            "--tmpfs", "/deps:rw,exec,nosuid,nodev,size=1024m,uid=10001,gid=10001,mode=0700",
        ))

    disk = environment.get("input_disk_bytes")
    if disk:
        idx = args.index("/workspace:rw,noexec,nosuid,nodev,size=64m,uid=10001,gid=10001,mode=0700")
        args[idx-1:idx+1] = ["--mount", "type=volume,destination=/workspace,volume-nocopy"]

    def execute(*argv, timeout=30, check=True, data=None):
        path = ("/deps/bin:" if requirements or v2 else "") + "/usr/local/bin:/usr/bin:/bin"
        if argv[0] is PYTHON:
            argv = (python, *argv[1:])
        elif argv[0] in {"python", "python3"}:
            argv = ("/deps/bin/python" if requirements or v2 else python, *argv[1:])
        interactive = ("-i",) if data is not None else ()
        command = (*DOCKER, "exec", *interactive, *(variable_args(lock["variables"]) if v2 else []),
                   "--env", f"PATH={path}", name, *argv)
        if disk and argv[-1] == "snapshot" and argv[1:4] == ("-I", "-B", "-c"):
            snapshot = private / (name + ".tar")
            with snapshot.open("xb") as target:
                result = host_command((*command, str(disk)), timeout=timeout, output=target)
            result.stdout = snapshot
            return result
        return host_command(command, timeout=timeout, check=check, data=data)

    host_command((*DOCKER, *args, image, "-I", "-c", "import time; time.sleep(2147483647)"))
    try:
        host_command((*DOCKER, "start", name))
        if disk:
            host_command((*DOCKER, "exec", "--user=0:0", name, python, "-ISB", "-c",
                          'import os; os.chmod("/workspace", 0o777)'))
        version = execute(PYTHON, "-ISB", "-c", "import sys; print(sys.version.split()[0])").stdout.decode().strip()
        if lock and version != lock["version"]:
            raise RuntimeError("Python version differs from the frozen interpreter.")
        declared = environment["python_version"]
        if declared and version != declared and not version.startswith(declared + "."):
            raise RuntimeError("The image Python version differs from the manifest.")
        if v2:
            params, data = installation(lock, private / "packages")
            with data:
                host_command((*DOCKER, "exec", "-i", "--user=0:0", name, python, "-ISB", "-c", INSTALL, params),
                             data=data, timeout=1200)
            if expose:
                shutil.copytree(private / "oracle", pending, dirs_exist_ok=True,
                                ignore=lambda path, names: hidden if Path(path) == private / "oracle" else ())
        if requirements:
            execute(PYTHON, "-I", "-m", "venv", "--without-pip", "/deps")
            execute(
                PYTHON, "-I", "-m", "pip", "--isolated", "--disable-pip-version-check",
                "--python", "/deps/bin/python", "install", "--no-index", "--no-cache-dir",
                "--only-binary=:all:", "--find-links=/wheels", *requirements, timeout=120,
            )
        yield execute
    finally:
        host_command((*DOCKER, "rm", "-fv", name))


def oracle_configuration(root, private, manifest, plan):
    oracle = plan["oracle"].copy()
    recorded = oracle.pop("bundle_hash")
    encoded = json.dumps(oracle, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    if sha256(encoded).hexdigest() != recorded or recorded != manifest["oracle_bundle_hash"]:
        raise ValueError("The frozen Oracle bundle hash does not match the manifest.")
    destination = private / "oracle"
    # Keep the host's temporary root private. The container UID must traverse
    # the mounted subtree even when the replay process inherits umask 077.
    destination.mkdir()
    destination.chmod(0o755)
    expected = {}
    for item in oracle["files"]:
        name, ref = item["path"], item["artifact"]
        digest = ref["sha256"]
        target = destination / relative(name)
        directory = destination
        for part in target.relative_to(destination).parts[:-1]:
            directory = directory / part
            directory.mkdir(exist_ok=True)
            directory.chmod(0o755)
        shutil.copyfile(verified(root / "artifacts" / digest, digest, ref["size_bytes"]), target)
        target.chmod(0o444)
        expected[name] = digest
    config = (
        json_value(destination / "verification.json") if "verification.json" in expected
        else {"script": next(iter(expected)), "inputs": []}
    )
    return oracle, config, json.dumps(expected)


def run_oracle(execute, script, digests, phase, assertion_ids, remaining, *, isolated=False):
    execute(PYTHON, "-I", "-B", "-c", VERIFY_MOUNT, digests, timeout=remaining())
    result = execute(*oracle_argv(f"/oracle/{script}", phase, isolated=isolated), timeout=remaining(), check=False)
    execute(PYTHON, "-I", "-B", "-c", VERIFY_MOUNT, digests, timeout=remaining())
    assertions = json.loads(result.stdout)["assertions"]
    if (
        len(assertions) != len(assertion_ids) or {item["id"] for item in assertions} != set(assertion_ids)
        or any(type(item["passed"]) is not bool for item in assertions)
        or result.returncode not in (0, 1) or (result.returncode == 0) != all(item["passed"] for item in assertions)
    ):
        raise ValueError("Oracle output differs from the approved assertion protocol.")
    checks = {item["id"]: item for item in assertions}
    return [
        {
            "id": name, "passed": checks[name]["passed"], "expected": checks[name].get("expected"),
            "observed": checks[name].get("observed"),
        }
        for name in assertion_ids
    ]


def workspace_files(source):
    for path in sorted(source.iterdir()):
        if path.name in {".git", "__pycache__"}:
            continue
        mode = path.lstat().st_mode
        if stat.S_ISDIR(mode):
            yield path
            yield from workspace_files(path)
        elif stat.S_ISREG(mode) and path.stat().st_nlink == 1:
            yield path
        else:
            raise RuntimeError("Replay workspaces support regular files and directories only.")


def patched_snapshot(snapshot, patch_path, candidate, disk=None):
    candidate.mkdir()
    with open_snapshot(snapshot) as archive:
        for item in archive:
            path = candidate / relative(item.name)
            if item.isdir():
                path.mkdir(parents=True, exist_ok=True)
            elif item.isfile():
                path.parent.mkdir(parents=True, exist_ok=True)
                with archive.extractfile(item) as source, path.open("xb") as target:
                    shutil.copyfileobj(source, target)
                path.chmod(0o755 if item.mode & 0o111 else 0o644)
            else:
                raise ValueError("Unexpected entry in the frozen workspace.")
    host_command(("git", "init", "--quiet", "--template="), cwd=candidate)
    host_command(("git", "apply", "--whitespace=nowarn", "--", str(patch_path)), cwd=candidate)
    size = 0
    target = BytesIO()
    output = candidate.with_suffix(".tar") if disk else None
    with (tarfile.open(output, "w:") if output else tarfile.open(fileobj=target, mode="w")) as archive:
        for count, path in enumerate(workspace_files(candidate), 1):
            size += path.stat().st_size if path.is_file() else 0
            if count > (500000 if disk else 8192) or size > (disk or 64 * 1024**2):
                raise RuntimeError("The replay workspace exceeds the snapshot limit.")
            name = relative(path.relative_to(candidate).as_posix())
            archive.add(path, arcname=str(name), recursive=False)
    return output or target.getvalue()


def contains_feature(failure, stdout, stderr):
    data = {"stdout": stdout, "stderr": stderr}[failure["stream"]]
    return bool(failure["excerpt"]) and failure["excerpt"] in data.decode("utf-8", "replace")


def trigger_fixed(failure, step, code, stdout, stderr):
    return step == failure["step"] and code == 0 and not contains_feature(failure, stdout, stderr)


def failure_assertion(failure, step, code, stdout, stderr):
    """The model selects the positive signal. Runtime and offline replay use the same predicate."""
    stream = failure["stream"]
    hit = contains_feature(failure, stdout, stderr)
    return {
        "id": "observed_failure",
        "passed": step == failure["step"] and code == failure["exit_code"] and hit,
        "expected": f'第 {failure["step"]} 步退出码 {failure["exit_code"]}，{stream} 包含「{failure["excerpt"]}」',
        "observed": f"第 {step} 步退出码 {code}，{stream} " + ("出现该特征" if hit else "未出现该特征"),
    }


def check_log(root, commands, failure, ref, label):
    log = json_value(verified(root / "artifacts" / ref["sha256"], ref["sha256"], ref["size_bytes"]))
    if (failure["decision"] not in ("same", "different") or log["label"] != label
            or log["truncated"] or not 1 <= failure["step"] <= len(commands)
            or log["argv"] != commands[failure["step"] - 1] or log["exit_code"] != failure["exit_code"]
            or failure["stream"] not in ("stdout", "stderr") or not failure["excerpt"]
            or failure["excerpt"] not in log[failure["stream"]]):
        raise ValueError("The recorded failure feature does not match its command log.")


def check_observation(root, commands, failure, step, result):
    check_log(root, commands, failure, failure["evidence"], "baseline.trigger")
    if failure.get("confirmation"):
        check_log(root, commands, failure, failure["confirmation"], "baseline.confirm")
    check = failure_assertion(failure, step, result.returncode, result.stdout, result.stderr)
    if not check["passed"]:
        raise RuntimeError("The recorded sandbox observation did not recur.")
    return check


def run_trigger(execute, commands, remaining):
    for step, argv in enumerate(commands, 1):
        result = execute(*argv, timeout=remaining(), check=False)
        if result.returncode or step == len(commands):
            return step, result
    raise ValueError("Missing reproduction commands.")


def check_locks(manifest, baseline, candidate):
    for key, selection in (("baseline_lock", baseline), ("candidate_lock", candidate)):
        if not selection:
            continue
        encoded = json.dumps(selection, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
        if sha256(encoded).hexdigest() != manifest[key + "_sha256"]:
            raise ValueError("Environment lock digest mismatch.")
        if any(selection[k] != baseline[k] for k in ("image_digest", "interpreter", "version", "architecture", "fixed")):
            raise ValueError("Changed locked runtime or immutable dependencies.")
        installed = {item["name"]: item["version"] for item in selection["files"] if item["filename"].endswith(".whl")}
        for pin in selection["fixed"]:
            name, version = pin.split("==")
            if installed.get(re.sub(r"[-_.]+", "-", name).lower()) != version:
                raise ValueError("Immutable package missing or changed.")


def replay_layers(root, private, image, environment, plan, workspace, original, candidate, deadline):
    before, after = plan["baseline_lock"], plan["candidate_lock"]
    checks = system_checks(before, after, plan["target"], changed_files(original, candidate))
    if not all(c["passed"] for c in checks):
        return checks
    failure = plan["failure_assessment"]
    rules = plan["oracle"]["rules"]
    exploratory = any(r["mode"] == "exploratory" for r in rules)
    directory = private / "oracle"

    @contextmanager
    def fresh(snapshot, lock, *, expose=True, reference=False):
        hidden = ("verification.json", "observed.py" if reference else "expected.py")
        with sandbox(private, image, environment, lock, expose=expose, hidden=hidden) as execute:
            remaining = deadline()
            execute(PYTHON, "-I", "-B", "-c", workspace, "restore", data=snapshot, timeout=remaining())
            yield execute, remaining

    for label in (["system.trigger", "system.repeat"] if exploratory else ["system.trigger"]):
        with fresh(candidate, after, expose=False) as (execute, remaining):
            step, result = run_trigger(execute, plan["reproduction_argv"][:failure["step"]], remaining)
            check = trigger_check(failure, step, result.returncode, result.stdout, result.stderr)
            checks.append({**check, "id": label})
            if not check["passed"]:
                return checks
    with fresh(original, before, reference=True) as (execute, remaining):
        expected = rule_values(execute(*rule_argv("expected"), timeout=remaining()).stdout, len(rules))
    if exploratory:
        supplement, = plan["supplements"]
        for key in ("observation", "source"):
            ref = supplement[key]
            file = verified(root / "artifacts" / ref["sha256"], ref["sha256"], ref["size_bytes"])
            if key == "source":
                shutil.copyfile(file, directory / "observed.py")
                (directory / "observed.py").chmod(0o444)
    (directory / "trigger.json").write_text(encode_value({
        "stdout": result.stdout.decode(errors="replace"), "stderr": result.stderr.decode(errors="replace"),
    }), encoding="utf-8")
    (directory / "trigger.json").chmod(0o444)
    with fresh(candidate, after) as (execute, remaining):
        observed = rule_values(execute(*rule_argv("observed"), timeout=remaining()).stdout, len(rules))
    return checks + [comparison(name, left, right) for name, left, right in
                     zip(plan["oracle"]["acceptance_assertions"], expected, observed, strict=True)]


def input_files(root, manifest, oracle):
    if manifest["schema_version"] != 3:
        if oracle.get("public_inputs"):
            raise ValueError("Expected a v3 input manifest.")
        return []
    ref = manifest["input_set_ref"]
    items = json_value(verified(root / "inputs/manifest.json", ref["sha256"], ref["size_bytes"]))
    if not items or items != oracle["public_inputs"] or not manifest["environment_spec"]["disk_bytes"]:
        raise ValueError("Inconsistent frozen inputs.")
    archives = []
    for item in items:
        for blob in [*item["parents"], item.get("recipe"), item.get("file_manifest"), item["archive"]]:
            if blob:
                digest = blob["sha256"]
                if not re.fullmatch("[a-f0-9]{64}", digest):
                    raise ValueError("Invalid input digest.")
                path = verified(root / "inputs/blobs" / digest, digest, blob["size_bytes"])
        archives.append(path)
    return archives


def replay(root):
    manifest = json_value(root / "run-manifest.json")
    if manifest["schema_version"] not in (1, 2, 3) or not manifest["replayable"]:
        raise RuntimeError("This archive contains evidence only, with no reproducible outcome.")
    plan = json_value(verified(root / "replay-plan.json", manifest["replay_plan_sha256"]))
    workspace = verified(root / "workspace.py", manifest["workspace_helper_sha256"]).read_text(encoding="utf-8")
    inputs = input_files(root, manifest, plan["oracle"])
    image = image_for(root, manifest)
    environment = dict(manifest["environment_spec"])
    environment["input_disk_bytes"] = environment.get("disk_bytes") if inputs else None

    def deadline():
        end = monotonic() + plan["max_execution_ms"] / 1000

        def remaining():
            seconds = end - monotonic()
            if seconds <= 0:
                raise RuntimeError("The approved replay time budget is exhausted.")
            return seconds

        return remaining

    with TemporaryDirectory(prefix="reproagent-replay-") as directory:
        private = Path(directory)
        oracle, config, digests = oracle_configuration(root, private, manifest, plan)
        wheels = private / "wheels"
        wheels.mkdir()
        wheels.chmod(0o755)
        for name, digest in manifest["wheel_sha256"].items():
            path = relative(name)
            if path.parent != PurePosixPath("wheels") or not path.name.endswith(".whl"):
                raise ValueError("Invalid wheel path in the manifest.")
            shutil.copyfile(verified(root / path, digest), wheels / path.name)
            (wheels / path.name).chmod(0o444)

        baseline = candidate = manifest.get("environment_lock")
        if manifest["schema_version"] >= 2:
            baseline, candidate = plan["baseline_lock"], plan["candidate_lock"]
            report = json_value(verified(root / "report.json", manifest["report_sha256"]))
            if (not baseline or baseline != manifest["baseline_lock"] or candidate != manifest["candidate_lock"]
                    or baseline != report["baseline"]["environment_lock"] or candidate and
                    not any(a.get("environment_lock") == candidate for a in report["attempts"])):
                raise ValueError("Environment lock mismatch.")
            check_locks(manifest, baseline, candidate)
            expected = {"packages/" + item["filename"]: item["sha256"]
                        for selection in (baseline, candidate) if selection for item in selection["files"]}
            if expected != manifest["package_sha256"]:
                raise ValueError("Dependency manifest differs from the environment locks.")
            (private / "packages").mkdir()
            for name, digest in expected.items():
                path = relative(name)
                if path.parent != PurePosixPath("packages"):
                    raise ValueError("Invalid package path.")
                shutil.copyfile(verified(root / path, digest), private / path)
        script = str(relative(config["script"]))
        reproduction = []
        snapshot = None
        with sandbox(private, image, environment, baseline) as execute:
            remaining = deadline()
            execute(PYTHON, "-I", "-B", "-c", VERIFY_MOUNT, digests, timeout=remaining())
            for archive in inputs:
                execute(PYTHON, "-I", "-B", "-c", workspace, "restore", data=archive, timeout=remaining())
            for name in config.get("inputs", []):
                path = relative(name)
                execute(
                    PYTHON, "-I", "-B", "-c", workspace, "write", str(path),
                    data=(private / "oracle" / path).read_bytes(), timeout=remaining(),
                )
            pristine = (execute(PYTHON, "-I", "-B", "-c", workspace, "snapshot", timeout=remaining()).stdout
                        if manifest["schema_version"] >= 2 else None)
            failure = plan.get("failure_assessment")
            step, result = run_trigger(execute, plan["reproduction_argv"], remaining)
            if failure:
                check = check_observation(root, plan["reproduction_argv"], failure, step, result)
                matched = failure["decision"] == "same"
            else:
                matched = result.returncode and any(
                    plan["original_failure"].strip() in stream.decode("utf-8", "replace")
                    for stream in (result.stdout, result.stderr)
                )
            if matched and not oracle["failure_assertions"]:
                if not failure or not failure.get("confirmation"):
                    raise ValueError("The runtime fault assertion lacks independent confirmation.")
                reproduction = [check]
            elif matched:
                reproduction = run_oracle(
                    execute, script, digests, "baseline", oracle["failure_assertions"], remaining,
                    isolated=manifest["schema_version"] >= 2,
                )
            if reproduction and all(item["passed"] for item in reproduction):
                snapshot = pristine or execute(PYTHON, "-I", "-B", "-c", workspace, "snapshot", timeout=remaining()).stdout

        validation = []
        reproduced = snapshot is not None
        verdict = "NOT_REPRODUCED"
        if reproduced:
            if manifest["schema_version"] >= 2 and not candidate:
                raise ValueError("Missing candidate environment.")
            original = snapshot
            patch = manifest["patch"]
            if patch:
                patch_path = verified(root / "changes.patch", patch["sha256"], patch["size_bytes"])
                snapshot = patched_snapshot(snapshot, patch_path, private / "candidate", environment["input_disk_bytes"])
            if oracle.get("rules"):
                validation = replay_layers(root, private, image, environment, plan, workspace, original, snapshot, deadline)
                fixed = all(check["passed"] for check in validation)
            else:
                with sandbox(private, image, environment, candidate) as execute:
                    remaining = deadline()
                    execute(PYTHON, "-I", "-B", "-c", workspace, "restore", data=snapshot, timeout=remaining())
                    validation = run_oracle(
                        execute, script, digests, "fix",
                        oracle["acceptance_assertions"] + oracle["regression_assertions"], remaining,
                        isolated=manifest["schema_version"] >= 2,
                    )
                    fixed = all(item["passed"] for item in validation)
                    if failure:
                        step, result = run_trigger(execute, plan["reproduction_argv"][:failure["step"]], remaining)
                        fixed = fixed and trigger_fixed(failure, step, result.returncode, result.stdout, result.stderr)
            verdict = "VERIFIED_CONDITIONAL" if fixed else "REPRODUCED_UNRESOLVED"
        result = {
            "verdict": verdict,
            "environment_setup": {"status": "PASSED", "assertions": []},
            "baseline_reproduction": {"status": "PASSED" if reproduced else "FAILED", "assertions": reproduction},
            "fix_verification": {
                "status": ("PASSED" if verdict == "VERIFIED_CONDITIONAL" else "FAILED") if reproduced else "NOT_RUN",
                "assertions": validation,
            },
        }
        if result != plan["expected"]:
            raise RuntimeError(f"Replay differs from the original verification: {json.dumps(result, ensure_ascii=False)}")
        return result


if __name__ == "__main__":
    print(json.dumps(replay(Path(__file__).resolve().parent), indent=2, ensure_ascii=False))
