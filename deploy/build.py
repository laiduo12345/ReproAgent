"""Build a self-contained Linux host from the locked backend, Web dist and local images."""
import argparse
import gzip
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from reproagent.launcher.bundle import files, image_id, docker, INPUT_TAG, PYTHON_TAG

ROOT = Path(__file__).resolve().parents[1]


def stage_runtime(target):
    base = Path(sys.base_prefix).resolve()
    if (sys.version_info[:2] != (3, 12) or base in (Path("/usr"), Path("/usr/local"))
            or base == Path(sys.prefix) or not (base / "lib/libpython3.12.so.1.0").exists()):
        raise SystemExit("Use an isolated uv environment backed by a managed CPython 3.12")
    runtime = target / "runtime"
    omit = shutil.ignore_patterns("__pycache__", "*.pyc", "site-packages")
    shutil.copytree(base, runtime, symlinks=True, ignore=omit)
    packages = Path("lib/python3.12/site-packages")
    src = Path(sys.prefix) / packages
    if not (src / "reproagent").is_dir() or (src / "reproagent.pth").exists():
        raise SystemExit("Run uv sync --locked --no-editable in a dedicated Linux environment")
    shutil.copytree(src, runtime / packages, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "direct_url.json"))
    code = ("from reproagent.infrastructure.storage import migrate; "
            "from reproagent.infrastructure.inputs import container; "
            "from reproagent.infrastructure.sandbox import provider,wheels; "
            "from reproagent.application.verification import replay; "
            "from reproagent.api import main; migrate('clean.sqlite3')")
    with TemporaryDirectory() as work:
        subprocess.run([runtime / "bin/python3", "-I", "-B", "-c", code], cwd=work, check=True)


def record_image_ids(packed, entries):
    """Sign only identities tied to this alias and its exact Linux amd64 config."""
    def sha(raw):
        return "sha256:" + hashlib.sha256(raw).hexdigest()

    def blob(identity):
        data = packed.extractfile("blobs/" + identity.replace(":", "/")).read()
        if sha(data) != identity:
            raise ValueError("Incorrect Docker descriptor digest")
        return json.loads(data)

    by_alias = {item["alias"]: item for item in entries.values()}
    for row in json.load(packed.extractfile("manifest.json")):
        raw = packed.extractfile(row["Config"]).read()
        config = json.loads(raw)
        if (config["os"], config["architecture"]) != ("linux", "amd64"):
            raise ValueError("Expected a Linux amd64 image configuration")
        for alias in row.get("RepoTags") or []:
            if alias not in by_alias:
                raise ValueError("Unexpected or duplicate Docker archive alias")
            item = by_alias.pop(alias)
            item["config_id"] = sha(raw)
            if item["id"] == item["config_id"]:
                continue  # Classic Docker already identifies the image by config digest.
            descriptor = blob(item["id"])
            candidates = [descriptor]
            if "manifests" in descriptor:
                candidates = [child for child in descriptor["manifests"]
                              if child.get("platform", {}).get("os") == "linux"
                              and child["platform"].get("architecture") == "amd64"]
            for candidate in candidates:
                identity = candidate.get("digest", item["id"])
                manifest = blob(identity) if "digest" in candidate else candidate
                if manifest["config"]["digest"] == item["config_id"]:
                    item["manifest_id"] = identity
                    break
            else:
                raise ValueError("Docker index and saved Linux amd64 configuration disagree")
    if by_alias:
        raise ValueError("Missing Docker archive alias")


def stage_images(stage, cache):
    entries = {}
    for kind, tag in (("python", PYTHON_TAG), ("inputs", INPUT_TAG)):
        identity = image_id(tag)
        if not identity or docker("image", "inspect", "--format", "{{.Os}}/{{.Architecture}}", tag) != "linux/amd64":
            raise SystemExit(f"Missing Linux amd64 image: {tag}")
        alias = f"reproagent-release/{kind}:{identity[7:23]}"
        existing = image_id(alias)
        if existing and existing != identity:
            raise SystemExit("Release alias is already in use")
        if not existing:
            docker("tag", identity, alias)
        entries[tag] = {"id": identity, "alias": alias,
                        "bytes": int(docker("image", "inspect", "--format", "{{.Size}}", identity))}
    cache.mkdir(parents=True, exist_ok=True)
    archive = cache / ("-".join(entry["id"][7:] for entry in entries.values()) + ".tar.gz")
    if not archive.exists():
        raw = stage / "export.tar"
        docker("image", "save", "-o", str(raw), *(entry["alias"] for entry in entries.values()), timeout=600)
        tmp = stage / "images.tmp"
        with raw.open("rb") as source, gzip.open(tmp, "wb", compresslevel=2) as out:
            shutil.copyfileobj(source, out, 1024**2)
        raw.unlink()
        shutil.move(tmp, archive)
    shutil.copyfile(archive, stage / "images.tar.gz")
    with tarfile.open(stage / "images.tar.gz", "r:gz") as packed:
        record_image_ids(packed, entries)
    return entries


def stage_git(stage, source):
    # Only local Git plumbing is used. Extract from the same Debian image as the tools.
    targets = {"usr/bin/git": "git.bin", "usr/share/doc/git/copyright": "git.COPYING",
               "usr/share/doc/libpcre2-8-0/copyright": "pcre.COPYING", "usr/share/doc/zlib1g/copyright": "zlib.COPYING",
               "lib/x86_64-linux-gnu/libz.so.1": "libz.so.1",
               "lib/x86_64-linux-gnu/libpcre2-8.so.0": "libpcre2-8.so.0"}
    dest = stage / "tools"
    dest.mkdir()
    data = subprocess.check_output(["docker", "-H", "unix:///var/run/docker.sock", "run", "--rm",
                                    "--pull=never", "--network=none", "--entrypoint=/bin/tar", source,
                                    "chf", "-", "-C", "/", *targets], timeout=60)
    import io
    with tarfile.open(fileobj=io.BytesIO(data)) as archive:
        for member, name in targets.items():
            (dest / name).write_bytes(archive.extractfile(member).read())
    (dest / "git.bin").chmod(0o755)
    (dest / "git").write_text('#!/bin/sh\nhere=$(dirname "$0")\nexport LD_LIBRARY_PATH="$here"\nexec "$here/git.bin" "$@"\n')
    (dest / "git").chmod(0o755)


def build(args):
    key = Ed25519PrivateKey.from_private_bytes(args.key.read_bytes())
    output = args.output.resolve()
    output.parent.mkdir(parents=True, exist_ok=True)
    if output.exists():
        raise SystemExit("Select a new output path")
    with TemporaryDirectory() as temp:
        payload = Path(temp) / "reproagent"
        payload.mkdir()
        stage_runtime(payload)
        shutil.copytree(ROOT / "apps/web/dist", payload / "web")
        if not (payload / "web/index.html").is_file():
            raise SystemExit("Build Web dist first")
        shutil.copyfile(ROOT / "deploy/reproagent", payload / "reproagent")
        (payload / "reproagent").chmod(0o755)
        mapping = stage_images(payload, args.cache)
        stage_git(payload, mapping[INPUT_TAG]["id"])
        from reproagent.infrastructure.storage.database import _MIGRATIONS
        locks = {name: hashlib.sha256((ROOT / name).read_bytes()).hexdigest()
                 for name in ("backend/uv.lock", "apps/web/package-lock.json")}
        spec = {"version": args.version, "arch": "x86_64", "format": 1, "schema": len(_MIGRATIONS),
                "locks": locks, "python": sys.version.split()[0],
                "image_space_MiB": 512 + (sum(item["bytes"] for item in mapping.values()) >> 20),
                "revision": subprocess.check_output(["git", "-C", ROOT, "rev-parse", "HEAD"], text=True).strip(),
                "images": mapping, "files": dict(files(payload))}
        raw = json.dumps(spec, sort_keys=True).encode()
        (payload / "release.json").write_bytes(raw)
        (payload / "release.pub").write_text(key.public_key().public_bytes_raw().hex())
        (payload / "release.sig").write_bytes(key.sign(raw))
        with tarfile.open(output, "x:gz", compresslevel=2) as archive:
            archive.add(payload, arcname="reproagent")
        print(f"{output} ({output.stat().st_size} bytes), public key {key.public_key().public_bytes_raw().hex()}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--version", required=True)
    parser.add_argument("--key", required=True, type=Path, help="Private Ed25519 signing seed outside the repository")
    parser.add_argument("--cache", type=Path, default=Path.home() / ".cache/reproagent-build")
    build(parser.parse_args())
