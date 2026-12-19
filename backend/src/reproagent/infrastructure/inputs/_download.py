"""Executed by the isolated tool image. Stdio is reserved for the fixed-route HTTP relay."""
from hashlib import file_digest
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tarfile
from threading import Thread
import zipfile


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        size = int(self.headers.get("Content-Length", 0))
        if not 0 <= size <= 1024**2 or "Transfer-Encoding" in self.headers:
            return self.send_error(400)
        print(json.dumps([self.path, size, self.headers.get("Git-Protocol", "")]), flush=True)
        sys.stdout.buffer.write(self.rfile.read(size))
        sys.stdout.buffer.flush()
        self.send_response(200)
        if self.path != "/file":
            kind = "result" if size else "advertisement"
            self.send_header("Content-Type", "application/x-git-upload-pack-" + kind)
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        while True:
            raw = sys.stdin.buffer.read(4)
            if len(raw) != 4:
                raise EOFError()
            count = int.from_bytes(raw, "big")
            block = sys.stdin.buffer.read(count)
            if len(block) != count:
                raise EOFError()
            self.wfile.write(b"%x\r\n" % count + block + b"\r\n")
            if not count:
                return

    do_POST = do_GET


def unpack(source, root, limit):
    total = 0
    zipped = zipfile.is_zipfile(source)
    with (zipfile.ZipFile(source) if zipped else tarfile.open(source, mode="r|gz")) as archive:
        for index, item in enumerate(archive.infolist() if zipped else archive):
            name = item.filename if zipped else item.name
            path = Path(name)
            if (path.is_absolute() or ".." in path.parts or "\\" in name or ":" in name or
                    index >= min(500000, limit // 512) or len(name) > 2048):
                raise ValueError("unsupported archive entry")
            if zipped:
                if (item.external_attr >> 16) & 0o170000 == 0o120000:
                    raise ValueError("symlink")
                if item.is_dir():
                    continue
                total += item.file_size
            else:
                if item.isdir():
                    continue
                if not item.isfile() or item.sparse:
                    raise ValueError("unsupported file")
                total += item.size
            if total > limit or total > max(32 << 20, source.stat().st_size * 200):
                raise ValueError("archive exceeds expansion limit")
            dest = root / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            with (archive.open(item) if zipped else archive.extractfile(item)) as src, dest.open("xb") as out:
                shutil.copyfileobj(src, out, 65536)
            if (item.external_attr >> 16 if zipped else item.mode) & 0o111:
                dest.chmod(0o755)


def main():
    server = HTTPServer(("127.0.0.1", 0), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    address = "http://127.0.0.1:%d" % server.server_port
    opts = json.loads(sys.argv[1])
    root = Path("/outputs")
    if not opts["git"]:
        src = Path("download")
        subprocess.run(["curl", "-q", "--fail", "--silent", "--show-error", "--max-time", "1800",
                        "--output", src, address + "/file"], check=True)
        with src.open("rb") as data:
            digest = file_digest(data, "sha256").hexdigest()
        if opts["digest"] and opts["digest"] != digest:
            raise ValueError("SHA-256 mismatch")
        if opts["extract"]:
            unpack(src, root, opts["limit"])
        else:
            src.rename(root / "file")
        Path("/work/result").write_text(digest)
        return
    os.environ.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL="/dev/null", GIT_TERMINAL_PROMPT="0",
                      GIT_ALLOW_PROTOCOL="http", GIT_LFS_SKIP_SMUDGE="1")
    git = ["git", "-c", "http.followRedirects=false", "-c", "core.hooksPath=/dev/null",
           "-c", "protocol.version=2", "-c", "fetch.fsckObjects=true"]
    ref = opts["ref"]
    exact = re.fullmatch("[0-9a-f]{40}", ref)
    if exact:
        subprocess.run([*git, "init", "-q", "repo"], check=True)
        subprocess.run([*git, "-C", "repo", "fetch", "-q", "--depth=1", address + "/repo", ref], check=True)
    else:
        branch = ["--branch", ref] if ref else []
        subprocess.run([*git, "clone", "-q", "--no-checkout", "--single-branch", "--depth=1", *branch,
                        address + "/repo", "repo"], check=True)
    git += ["-C", "repo"]
    commit = subprocess.check_output([*git, "rev-parse", "FETCH_HEAD" if exact else "HEAD"]).decode().strip()
    if exact and ref != commit:
        raise ValueError("commit mismatch")
    with subprocess.Popen([*git, "cat-file", "--batch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE) as blobs:
        listing = subprocess.check_output([*git, "ls-tree", "-rz", commit])
        total = 0
        for row in listing.split(b"\0")[:-1]:
            meta, name = row.split(b"\t", 1)
            mode, kind, key = meta.split()
            if mode == b"160000" and kind == b"commit":
                # Match a non-recursive clone. Never resolve URLs from .gitmodules.
                continue
            path = Path(name.decode())
            if (mode not in (b"100644", b"100755") or path.is_absolute() or ".." in path.parts or
                    ".git" in path.parts or "\\" in str(path)):
                raise ValueError("unsupported Git entry")
            blobs.stdin.write(key + b"\n")
            blobs.stdin.flush()
            blob, obj, length = blobs.stdout.readline().split()
            size = int(length)
            total += size
            if obj != b"blob" or key != blob or total > opts["limit"]:
                raise ValueError("invalid or oversized Git object")
            dest = root / path
            dest.parent.mkdir(parents=True, exist_ok=True)
            with dest.open("xb") as out:
                while size:
                    data = blobs.stdout.read(min(65536, size))
                    if not data or data.startswith(b"version https://git-lfs.github.com/spec/v1\n"):
                        raise ValueError("missing or LFS object")
                    out.write(data)
                    size -= len(data)
            if blobs.stdout.read(1) != b"\n":
                raise ValueError("invalid Git content")
            if mode == b"100755":
                dest.chmod(0o755)
        blobs.stdin.close()
        if blobs.wait():
            raise ValueError("git export failed")
    Path("/work/result").write_text(commit)


if __name__ == "__main__":
    main()
