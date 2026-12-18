"""Numbered, bounded excerpts for the model, separate from the stored bytes."""
from reproagent.application.agents.errors import ToolExecutionError


def _indent(line):
    return len(line) - len(line.lstrip())


def numbered(data, offset, limit, *, mode="slice", anchor_line=None, max_levels=0,
             include_siblings=False, include_header=True, max_lines=None):
    lines = data.decode("utf-8", errors="replace").expandtabs(4).splitlines()
    start = offset - 1
    end = min(len(lines), start + limit)
    if mode == "indentation":
        anchor = (anchor_line or offset) - 1
        if anchor >= len(lines):
            raise ToolExecutionError(f"Anchor outside file ({len(lines)} lines).")
        start, level, parents = anchor, _indent(lines[anchor]), 0
        for i in range(anchor - 1, -1, -1):
            if max_levels and parents >= max_levels:
                break
            if lines[i].strip() and _indent(lines[i]) < level:
                start, level = i, _indent(lines[i])
                parents += 1
        if include_header:
            while start and lines[start-1].lstrip().startswith(("@", "#")):
                start -= 1
        end = anchor + 1
        while end < len(lines):
            if lines[end].strip() and _indent(lines[end]) <= level and (
                not include_siblings or _indent(lines[end]) < level
            ):
                break
            end += 1
        cap = max_lines or limit
        start = max(start, anchor - cap + 1)
        end = min(end, start + cap)
    if start >= len(lines):
        return f"[EOF, {len(lines)} lines]"
    return "\n".join([*(f"L{i+1}: {lines[i][:2000]}" + (" …" if len(lines[i]) > 2000 else "")
                        for i in range(start, end)), f"[lines {start+1}-{end} of {len(lines)}]"])


async def log_slice(store, ref, offset, limit, grep):
    """Scan in chunks even when an untrusted process emits a single giant line."""
    found, number, carry, skip = [], 0, b"", False
    async for chunk in store.iter_bytes(ref.artifact_id):
        rows = chunk.split(b"\n")
        for i, row in enumerate(rows):
            if not skip:
                carry += row[:8192-len(carry)]
                skip = len(carry) >= 8192
            if i == len(rows) - 1:
                break
            number += 1
            line = carry.decode(errors="replace").rstrip("\r") + (" …" if skip else "")
            if number >= offset and (not grep or grep.casefold() in line.casefold()):
                found.append(f"L{number}: {line}")
                if len(found) == limit:
                    return "\n".join(found)
            carry, skip = b"", False
    if carry and number + 1 >= offset:
        line = carry.decode(errors="replace")
        if not grep or grep.casefold() in line.casefold():
            found.append(f"L{number+1}: {line}")
    return "\n".join(found + ["[EOF]"])
