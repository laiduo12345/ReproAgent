"""Translate one cancelled, local Codex request into a bounded sandbox proposal."""

from pathlib import Path
import re
from typing import Literal

from reproagent.domain.models import canonical_json_sha256

from .adapters import JSON, SandboxProposal


# Compare complete displays to known commands. Never parse or run model-provided shell text.
VERSION_CHECK = ("python", "--version")
_VERSION_DISPLAYS = {"python --version"} | {
    f"{shell} {mode} 'python --version'"
    for shell in ("/bin/bash", "/usr/bin/bash", "/bin/sh", "/usr/bin/sh") for mode in ("-c", "-lc")
}


def _addition(root: Path, changes: object) -> str | None:
    # The private host cwd is empty. Only an addition has a verifiable preimage there.
    # git apply --cached also requires that the target is absent in the candidate.
    if not isinstance(changes, list) or len(changes) != 1 or not isinstance(changes[0], dict):
        return None
    change = changes[0]
    path, text = change.get("path"), change.get("diff")
    if change.get("kind") != {"type": "add"} or not isinstance(path, str) or not isinstance(text, str):
        return None
    if not path.startswith(str(root) + "/") or not text or "\0" in text or len(text) > 131_072:
        return None
    relative = path[len(str(root)) + 1:]
    if not re.fullmatch(r"[\w./-]+", relative) or any(p in ("", ".", "..") for p in relative.split("/")):
        return None
    lines = text.removesuffix("\n").split("\n")
    body = "".join("+" + line + "\n" for line in lines)
    if not text.endswith("\n"):
        body += "\\ No newline at end of file\n"
    patch = (
        f"diff --git a/{relative} b/{relative}\nnew file mode 100644\n"
        f"--- /dev/null\n+++ b/{relative}\n@@ -0,0 +1,{len(lines)} @@\n{body}"
    )
    return patch if len(patch) <= 131_072 else None


class ProposalCapture:
    def __init__(self, root: Path):
        self.root = root
        self.pending: dict[str, JSON] = {}
        self.requested = False
        self.proposal: SandboxProposal | None = None

    def observe(self, method: str, item: JSON) -> None:
        key = item.get("id")
        if not isinstance(key, str) or not key:
            return
        if method == "item/completed":
            self.pending.pop(key, None)
        elif method == "item/started" and item.get("status") == "inProgress":
            self.pending[key] = item

    async def intercept(self, method: str, params: JSON) -> Literal["cancel"]:
        # Fail closed on additional requests while interrupting the same turn.
        previous, self.requested = self.requested, True
        self.proposal = None
        item = self.pending.get(params.get("itemId"))
        if previous or not item or params.get("environmentId", "local") != "local" or any(params.get(field) is not None for field in (
            "networkApprovalContext", "additionalPermissions", "grantRoot", "proposedNetworkPolicyAmendments",
        )):
            return "cancel"
        digest = canonical_json_sha256([
            params["threadId"], params["turnId"], method, item["id"], params.get("approvalId"),
        ])
        if method == "item/commandExecution/requestApproval" and item.get("type") == "commandExecution":
            if (
                params.get("kind", "command") == "command"
                and params.get("cwd") == item.get("cwd") == str(self.root)
                and params.get("command") == item.get("command") in _VERSION_DISPLAYS
            ):
                self.proposal = SandboxProposal(digest, argv=VERSION_CHECK)
        elif method == "item/fileChange/requestApproval" and item.get("type") == "fileChange":
            if patch := _addition(self.root, item.get("changes")):
                self.proposal = SandboxProposal(digest, patch=patch)
        return "cancel"
