"""Resolve all V4A edits against a host snapshot before touching the sandbox."""
import base64
from dataclasses import dataclass
import json
import re

from reproagent.domain.ports import WorkspaceInputError


@dataclass(frozen=True)
class Edit:
    kind: str
    path: str
    target: str | None
    lines: list[str]


_HEADER = re.compile(r"\*\*\* (Add|Update|Delete) File: (.+)")
_MARKS = str.maketrans("“”‘’—–−‐\u00a0", "\"\"''---- ")


def parse(patch: str) -> list[Edit]:
    lines = patch.splitlines()
    if (len(lines) < 3 or lines[0] != "*** Begin Patch" or lines[-1] != "*** End Patch"
            or len(patch.encode()) > 512 * 1024 or "\0" in patch):
        raise WorkspaceInputError("Expected a bounded *** Begin Patch ... *** End Patch block.")
    i, edits, used = 1, [], set()
    while i < len(lines) - 1:
        match = _HEADER.fullmatch(lines[i])
        if not match:
            raise WorkspaceInputError(f"Expected Add/Update/Delete File at patch line {i + 1}.")
        kind, path = match.groups()
        i += 1
        target = None
        if kind == "Update" and lines[i].startswith("*** Move to: "):
            target = lines[i][13:]
            i += 1
        for name in (path, target) if target is not None else (path,):
            if (not name or "\\" in name or any(p in ("", ".", "..", ".git") for p in name.split("/"))
                    or name in used):
                raise WorkspaceInputError("Expected unique workspace-relative paths.")
            used.add(name)
        start = i
        while i < len(lines) - 1 and not _HEADER.fullmatch(lines[i]):
            i += 1
        body = lines[start:i]
        if ((kind == "Add" and any(not line.startswith("+") for line in body))
                or (kind == "Delete" and body) or (kind == "Update" and not body and not target)):
            raise WorkspaceInputError(f"Invalid {kind} body at patch line {start + 1}.")
        edits.append(Edit(kind, path, target, body))
    return edits


def seek_sequence(lines, expected, start=0, *, eof=False):
    if not expected:
        return len(lines)
    for normalize in (str, str.rstrip, str.strip, lambda s: s.strip().translate(_MARKS)):
        needle = list(map(normalize, expected))
        hits = []
        end = len(lines) - len(needle)
        for i in range(max(start, end) if eof else start, end + 1):
            if normalize(lines[i]) != needle[0]:
                continue
            if all(normalize(lines[i + j]) == text for j, text in enumerate(needle)):
                hits.append(i)
                if len(hits) == 5:
                    break
        if len(hits) > 1:
            raise WorkspaceInputError(f"ambiguous_match at lines {[n + 1 for n in hits]}. Add surrounding context.")
        if hits:
            return hits[0]
    raise WorkspaceInputError(f"No match after line {start}. Re-read the file and use a more specific anchor.")


def update(data, body):
    if not body:
        return data
    try:
        text = data.decode()
    except UnicodeDecodeError:
        raise WorkspaceInputError("Expected a UTF-8 text file.") from None
    nl = "\r\n" if "\r\n" in text else "\n"
    lines, cursor, index = text.splitlines(), 0, 0
    while index < len(body):
        if body[index].startswith("@@"):
            anchor = body[index][2:].strip()
            if anchor:
                cursor = seek_sequence(lines, [anchor], cursor) + 1
            index += 1
        start = index
        while index < len(body) and not body[index].startswith("@@"):
            index += 1
        chunk = body[start:index]
        eof = bool(chunk and chunk[-1] == "*** End of File")
        if eof:
            chunk.pop()
        if not chunk or any(not row or row[0] not in "+- " for row in chunk):
            raise WorkspaceInputError("Prefix hunk lines with space, + or -.")
        before = [row[1:] for row in chunk if row[0] != "+"]
        offset = seek_sequence(lines, before, cursor, eof=eof)
        out, n = [], offset
        for row in chunk:
            if row[0] == " ":
                out.append(lines[n])
            elif row[0] == "+":
                out.append(row[1:])
            n += row[0] != "+"
        lines[offset:n] = out
        cursor = offset + len(out)
    return (nl.join(lines) + (nl if lines and text.endswith("\n") else "")).encode()


def resolve(entries, patch):
    result = {}
    for edit in parse(patch):
        src, dest = edit.path, edit.target or edit.path
        if (edit.kind == "Add" or edit.target) and dest in entries:
            raise WorkspaceInputError("Destination already exists.")
        if edit.kind == "Add":
            content, mode = "".join(row[1:] + "\n" for row in edit.lines).encode(), False
        else:
            if src not in entries:
                raise WorkspaceInputError("Source does not exist. Check list_dir.")
            if edit.kind == "Delete" or edit.target:
                result[src] = None
            if edit.kind == "Delete":
                continue
            content = update(entries[src].data, edit.lines)
            mode = entries[src].mode == "100755"
        result[dest] = [mode, base64.b64encode(content).decode()]
    return json.dumps(result).encode()
