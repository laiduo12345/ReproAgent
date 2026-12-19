"""Canonical tar streams for immutable task inputs. Nothing is extracted onto the host."""
from contextlib import contextmanager
from hashlib import file_digest, sha256
import json
from pathlib import Path
import tarfile
from unicodedata import normalize

from reproagent.infrastructure.mcp.inputs import redact

_RESERVED = {".git", "__pycache__", "verification.json", "expected.py", "observed.py", "oracle"}


def safe_path(path: str):
    parts = path.split("/")
    if (len(parts) > 64 or len(path.encode()) > 2048 or any(
            not s or s != s.rstrip(". ") or s.casefold() in _RESERVED or len(s.encode()) > 255
            for s in parts) or any(ord(c) < 32 or c in "\\:" for c in path)):
        raise ValueError("不支持此文件路径或保留名称")
    return path


class InputArchive(Path):
    """Disk-backed equivalent of a bytes seed, including its size for volume accounting."""

    def __bool__(self):
        # Like Path, this also represents a destination before tarfile creates it.
        return True

    def __len__(self):
        return self.stat().st_size


class EmptyTree(ValueError):
    """No regular files were written to the output directory."""


class Names:
    def __init__(self):
        self.files = set()
        self.directories = {}

    def add(self, path):
        key = normalize("NFC", safe_path(path)).casefold()
        if key in self.files or key in self.directories:
            raise ValueError("输入路径重复或与目录冲突")
        self.files.add(key)
        parts = path.split("/")
        for i in range(1, len(parts)):
            parent = "/".join(parts[:i])
            folded = normalize("NFC", parent).casefold()
            if folded in self.files or self.directories.setdefault(folded, parent) != parent:
                raise ValueError("输入路径存在大小写或类型冲突")


def copy_tree(source, dest, names, *, limit, target="", single=False, is_docker=False):
    total = count = 0
    with tarfile.open(fileobj=source, mode="r|") as archive:
        for entry in archive:
            if entry.isdir():
                continue
            if not entry.isfile() or entry.sparse or entry.size < 0:
                raise ValueError("仅支持普通文件")
            path = entry.name.removeprefix("./") if is_docker else entry.name
            if single and path != "file":
                raise ValueError("非预期的下载内容")
            path = target if single else (f"{target}/{path}" if target else path)
            names.add(path)
            total += entry.size
            count += 1
            if total > limit or count > min(500_000, limit // 512):
                raise ValueError("超出材料容量或文件数量限制")
            info = tarfile.TarInfo(path)
            info.mode = 0o755 if entry.mode & 0o111 else 0o644
            info.size = entry.size
            dest.addfile(info, archive.extractfile(entry))
    if not count:
        raise EmptyTree("未得到任何文件")
    return count, total


@contextmanager
def checked_file(root: Path, ref):
    path = root / ref.artifact_id
    if path.parent != root or path.is_symlink() or not path.is_file():
        raise ValueError("缺少原始材料")
    with path.open("rb") as f:
        h = sha256()
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
        if f.tell() != ref.size_bytes or h.hexdigest() != ref.sha256:
            raise ValueError("材料校验失败")
        f.seek(0)
        yield f


def normalize_tree(source, dest, request, limit):
    with source.open("rb") as raw, tarfile.open(dest, "w:") as out:
        return copy_tree(raw, out, Names(), limit=limit, is_docker=True, target=request.target,
                         single=not request.git and not request.extract)


def write_manifest(path, target):
    with tarfile.open(path, "r:") as archive, target.open("xb") as out:
        for entry in archive:
            row = dict(path=entry.name, mode=oct(entry.mode), size_bytes=entry.size,
                       sha256=file_digest(archive.extractfile(entry), "sha256").hexdigest())
            out.write(json.dumps(row, ensure_ascii=False, sort_keys=True).encode() + b"\n")


def combine(root, items, dest, limit, extra=()):
    names = Names()
    with tarfile.open(dest, "w:") as out:
        for item in items:
            with checked_file(root, item.archive) as raw:
                count, size = copy_tree(raw, out, names, limit=limit)
                if (count, size) != (item.file_count, item.unpacked_bytes):
                    raise ValueError("输入清单与文件不匹配")
                limit -= size
        for item in extra:
            names.add(item.path)
            with checked_file(root, item.artifact) as data:
                info = tarfile.TarInfo(item.path)
                info.size = item.artifact.size_bytes
                limit -= info.size
                if limit < 0:
                    raise ValueError("实验材料超出磁盘额度")
                out.addfile(info, data)
    return dest


def inspect_tree(root, item, path, offset):
    # Page metadata, read bounded slices even for multi-GB samples.
    with checked_file(root, item.archive) as f, tarfile.open(fileobj=f, mode="r:") as archive:
        rows = []
        for index, info in enumerate(archive):
            if path:
                if info.name == path:
                    content = archive.extractfile(info)
                    if Path(path).name.lower().startswith(".env") or path.lower().endswith((".key", ".pem")):
                        raise ValueError("不允许读取凭据文件")
                    start = max(0, min(offset, info.size) - 65536)
                    content.seek(start)
                    data = content.read(65536 * 2 + 16384)
                    if b"PRIVATE KEY-----" in data:
                        raise ValueError("不允许读取私钥")
                    masked = redact(data.decode("utf-8", "surrogateescape")).encode("utf-8", "surrogateescape")
                    excerpt = masked[offset - start:offset - start + 16384]
                    return dict(path=path, offset=offset, size=info.size, text=excerpt.decode("utf-8", "replace"))
            elif index >= offset:
                rows.append(dict(path=info.name, size=info.size))
                if len(rows) == 60:
                    break
        if path:
            raise ValueError("未找到此输入文件")
        return dict(files=rows, next_offset=offset + len(rows) if len(rows) == 60 else None)
