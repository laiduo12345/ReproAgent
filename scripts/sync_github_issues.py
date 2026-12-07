#!/usr/bin/env python3
"""Batch-sync ReproAgent Milestones, Labels, and Issues via GitHub CLI (`gh`).

Features:
- Pure Python 3.12 standard library (Windows / WSL / Linux / macOS compatible).
- Strict manifest validation (unique keys, valid refs, DAG check, CI branch/PR regex).
- Idempotent creation via embedded `<!-- reproagent-issue-key: KEY -->` markers.
- 2-pass cross-reference linking (`depends_on` / `unblocks` resolve to real `#number`).
- Safe UTF-8 `--body-file` delivery (avoids Windows shell encoding issues).

Examples:
    python scripts/sync_github_issues.py --dry-run
    python scripts/sync_github_issues.py --milestones M0 --dry-run
    python scripts/sync_github_issues.py --milestones M0 M1
    python scripts/sync_github_issues.py --update-existing
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_MANIFEST = REPO_ROOT / "docs" / "todos" / "issues-manifest.json"

MARKER_RE = re.compile(r"<!--\s*reproagent-issue-key:\s*([A-Za-z0-9_-]+)\s*-->")

# Mirrors `.github/workflows/ci.yml` contribution format check.
_KIND = r"(?:feat|fix|docs|refactor|test|build|ci|chore)"
_SLUG = r"[a-z0-9]+(?:-[a-z0-9]+)*"
BRANCH_RE = re.compile(rf"{_KIND}/{_SLUG}")
PR_TITLE_RE = re.compile(rf"{_KIND}(?:\({_SLUG}\))?: \S.*")


def run_cmd(args: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(
        args,
        cwd=REPO_ROOT,
        text=True,
        encoding="utf-8",
        errors="replace",
        capture_output=True,
    )
    if check and result.returncode != 0:
        cmd_str = " ".join(args)
        raise RuntimeError(
            f"Command failed ({result.returncode}): {cmd_str}\n"
            f"stdout: {result.stdout.strip()}\n"
            f"stderr: {result.stderr.strip()}"
        )
    return result


def detect_repo() -> str:
    res = run_cmd(["git", "remote", "get-url", "origin"], check=False)
    url = res.stdout.strip()
    if not url:
        raise RuntimeError("Could not detect git origin remote; pass --repo OWNER/REPO.")
    match = re.search(r"github\.com[:/]([^/]+/[^/.]+?)(?:\.git)?$", url)
    if not match:
        raise RuntimeError(f"Unsupported origin URL '{url}'; pass --repo OWNER/REPO.")
    return match.group(1)


def load_and_validate_manifest(path: Path) -> dict[str, Any]:
    data = json.loads(path.read_text(encoding="utf-8"))
    errors: list[str] = []

    milestones = data.get("milestones", [])
    labels = data.get("labels", [])
    issues = data.get("issues", [])

    milestone_codes = {m["code"]: m for m in milestones}
    label_names = {lb["name"] for lb in labels}

    issue_keys: set[str] = set()
    for item in issues:
        key = item["key"]
        if key in issue_keys:
            errors.append(f"Duplicate issue key: {key}")
        issue_keys.add(key)

        if item["milestone_code"] not in milestone_codes:
            errors.append(f"{key}: unknown milestone_code '{item['milestone_code']}'")

        for lb in item.get("labels", []):
            if lb not in label_names:
                errors.append(f"{key}: unknown label '{lb}'")

        branch = item.get("suggested_branch", "")
        if branch and not BRANCH_RE.fullmatch(branch):
            errors.append(f"{key}: suggested_branch '{branch}' violates CI regex")

        pr_title = item.get("suggested_pr_title", "")
        if pr_title and not PR_TITLE_RE.fullmatch(pr_title):
            errors.append(f"{key}: suggested_pr_title '{pr_title}' violates CI regex")

        scope_doc = item.get("scope_doc", "")
        if scope_doc and not (REPO_ROOT / scope_doc).exists():
            errors.append(f"{key}: scope_doc '{scope_doc}' does not exist")

    # Cross-reference checks + cycle detection on depends_on.
    adj: dict[str, list[str]] = {}
    for item in issues:
        key = item["key"]
        deps = item.get("depends_on", [])
        adj[key] = deps
        for ref in deps:
            if ref not in issue_keys:
                errors.append(f"{key}: depends_on unknown key '{ref}'")
            elif ref == key:
                errors.append(f"{key}: self-dependency")
        for ref in item.get("unblocks", []):
            if ref not in issue_keys:
                errors.append(f"{key}: unblocks unknown key '{ref}'")

    visiting: set[str] = set()
    visited: set[str] = set()

    def dfs(node: str) -> None:
        if node in visited:
            return
        if node in visiting:
            errors.append(f"Dependency cycle detected involving '{node}'")
            return
        visiting.add(node)
        for nxt in adj.get(node, []):
            if nxt in adj:
                dfs(nxt)
        visiting.remove(node)
        visited.add(node)

    for k in adj:
        dfs(k)

    if errors:
        raise ValueError("Manifest validation failed:\n- " + "\n- ".join(errors))

    return data


def format_ref(key: str, key_to_num: dict[str, int], key_to_title: dict[str, str]) -> str:
    num = key_to_num.get(key)
    short_title = key_to_title.get(key, "").removeprefix("[Task] ").strip()
    if num is not None:
        return f"#{num} (`{key}` {short_title})"
    return f"`{key}` ({short_title})"


def render_issue_body(
    item: dict[str, Any],
    key_to_num: dict[str, int],
    key_to_title: dict[str, str],
) -> str:
    key = item["key"]
    dirs = ", ".join(f"`{d}`" for d in item.get("directories", [])) or "无"
    reqs = ", ".join(f"`{r}`" for r in item.get("requirements", [])) or "无"
    deps = item.get("depends_on", [])
    unblocks = item.get("unblocks", [])
    is_gate = "gate" in item.get("labels", [])

    dep_text = (
        "、".join(format_ref(k, key_to_num, key_to_title) for k in deps)
        if deps
        else "无（可直接启动）"
    )
    unblock_text = (
        "、".join(format_ref(k, key_to_num, key_to_title) for k in unblocks)
        if unblocks
        else "阶段收口"
    )

    scope_doc = item["scope_doc"]
    contract_doc = "docs/work-division-and-contracts.md"
    doc_ref = (
        f"`{scope_doc}`"
        if scope_doc == contract_doc
        else f"`{scope_doc}` · `{contract_doc}`"
    )

    lines: list[str] = [
        f"<!-- reproagent-issue-key: {key} -->",
        "",
        "### 目标与范围",
        "",
        item["summary"],
        "",
        f"- **任务编号**：`{key}`",
        f"- **对应文档**：{doc_ref}",
        f"- **涉及目录**：{dirs}",
        f"- **关联需求**：{reqs}",
        f"- **跨模块配合**：{item['cooperation']}",
        f"- **前置依赖**：{dep_text}",
        f"- **解除阻塞**：{unblock_text}",
    ]

    if is_gate and deps:
        lines.extend(["", "#### 前置关口检查清单", ""])
        for dep in deps:
            lines.append(f"- [ ] {format_ref(dep, key_to_num, key_to_title)}")

    lines.extend(["", "### 完成标准", ""])
    for criterion in item.get("acceptance", []):
        lines.append(f"- [ ] {criterion}")

    branch = item.get("suggested_branch")
    pr_title = item.get("suggested_pr_title")
    self_num = key_to_num.get(key)
    closes_hint = f"Closes #{self_num}" if self_num is not None else "Closes #<本 Issue 编号>"
    if branch or pr_title:
        lines.extend(["", "#### 协作建议（对齐 `docs/contributing.md`）", ""])
        if branch:
            lines.append(f"- 建议分支：`{branch}`")
        if pr_title:
            lines.append(f"- 建议 PR 标题：`{pr_title}`")
        lines.append(f"- PR 合并关联：在 PR 正文填写 `{closes_hint}`")

    lines.append("")
    return "\n".join(lines)


def ensure_gh_ready() -> None:
    if shutil.which("gh") is None:
        raise RuntimeError("GitHub CLI (`gh`) not found in PATH. Install it from https://cli.github.com/.")
    res = run_cmd(["gh", "auth", "status"], check=False)
    if res.returncode != 0:
        raise RuntimeError(
            "GitHub CLI is not authenticated. Run `gh auth login` first.\n"
            f"{res.stderr.strip()}"
        )


def sync_labels(repo: str, labels: list[dict[str, str]], *, dry_run: bool) -> None:
    print(f"\n[1/4] Labels ({len(labels)})")
    for lb in labels:
        name = lb["name"]
        color = lb["color"].lstrip("#")
        desc = lb["description"]
        if dry_run:
            print(f"  [dry-run] ensure label '{name}' (#{color}) - {desc}")
            continue
        run_cmd(
            [
                "gh",
                "label",
                "create",
                name,
                "--repo",
                repo,
                "--color",
                color,
                "--description",
                desc,
                "--force",
            ]
        )
        print(f"  [ok] label '{name}'")


def sync_milestones(
    repo: str,
    milestones: list[dict[str, str]],
    *,
    dry_run: bool,
) -> dict[str, int]:
    print(f"\n[2/4] Milestones ({len(milestones)})")
    if dry_run:
        for m in milestones:
            print(f"  [dry-run] ensure milestone '{m['title']}'")
        return {}

    res = run_cmd(
        ["gh", "api", f"repos/{repo}/milestones?state=all&per_page=100"]
    )
    existing = {m["title"]: m["number"] for m in json.loads(res.stdout)}

    title_to_num: dict[str, int] = dict(existing)
    for m in milestones:
        title = m["title"]
        desc = m["description"]
        if title in existing:
            print(f"  [skip] milestone exists: '{title}' (#{existing[title]})")
            continue
        created = run_cmd(
            [
                "gh",
                "api",
                "--method",
                "POST",
                f"repos/{repo}/milestones",
                "-f",
                f"title={title}",
                "-f",
                f"description={desc}",
            ]
        )
        num = json.loads(created.stdout)["number"]
        title_to_num[title] = num
        print(f"  [created] milestone '{title}' (#{num})")
    return title_to_num


def fetch_existing_issues(repo: str) -> tuple[dict[str, int], dict[str, int]]:
    res = run_cmd(
        [
            "gh",
            "issue",
            "list",
            "--repo",
            repo,
            "--state",
            "all",
            "--limit",
            "500",
            "--json",
            "number,title,body",
        ]
    )
    by_key: dict[str, int] = {}
    by_title: dict[str, int] = {}
    for issue in json.loads(res.stdout):
        num = issue["number"]
        by_title[issue["title"]] = num
        m = MARKER_RE.search(issue.get("body") or "")
        if m:
            by_key[m.group(1)] = num
    return by_key, by_title


def write_temp_body(content: str) -> Path:
    tmp = tempfile.NamedTemporaryFile(
        mode="w",
        encoding="utf-8",
        suffix=".md",
        delete=False,
    )
    with tmp:
        tmp.write(content)
    return Path(tmp.name)


def sync_issues(
    repo: str,
    data: dict[str, Any],
    selected_codes: set[str] | None,
    *,
    dry_run: bool,
    update_existing: bool,
) -> None:
    milestone_by_code = {m["code"]: m["title"] for m in data["milestones"]}
    all_issues = data["issues"]
    key_to_title = {item["key"]: item["title"] for item in all_issues}
    target_issues = [
        item
        for item in all_issues
        if selected_codes is None or item["milestone_code"] in selected_codes
    ]

    print(f"\n[3/4] Issues Pass 1 - Create missing ({len(target_issues)} selected)")
    if dry_run:
        for item in target_issues:
            m_title = milestone_by_code[item["milestone_code"]]
            lbs = ", ".join(item["labels"])
            deps = ", ".join(item["depends_on"]) or "-"
            print(f"  [dry-run] {item['key']:8s} | {m_title[:2]} | {item['title']}")
            print(f"            labels=[{lbs}] deps=[{deps}]")
        print("\n[4/4] Issues Pass 2 - Cross-link resolution (skipped in dry-run)")
        return

    existing_by_key, existing_by_title = fetch_existing_issues(repo)
    key_to_num: dict[str, int] = dict(existing_by_key)
    for item in all_issues:
        k = item["key"]
        if k not in key_to_num and item["title"] in existing_by_title:
            key_to_num[k] = existing_by_title[item["title"]]

    created_keys: set[str] = set()
    for item in target_issues:
        key = item["key"]
        if key in key_to_num:
            print(f"  [exists] {key} -> #{key_to_num[key]} ({item['title']})")
            continue

        body = render_issue_body(item, key_to_num, key_to_title)
        body_file = write_temp_body(body)
        try:
            cmd = [
                "gh",
                "issue",
                "create",
                "--repo",
                repo,
                "--title",
                item["title"],
                "--milestone",
                milestone_by_code[item["milestone_code"]],
                "--body-file",
                str(body_file),
            ]
            for lb in item["labels"]:
                cmd.extend(["--label", lb])
            res = run_cmd(cmd)
        finally:
            body_file.unlink(missing_ok=True)

        url = res.stdout.strip().splitlines()[-1]
        num_match = re.search(r"/issues/(\d+)$", url)
        if not num_match:
            raise RuntimeError(f"Unexpected `gh issue create` output: {res.stdout}")
        num = int(num_match.group(1))
        key_to_num[key] = num
        created_keys.add(key)
        print(f"  [created] {key} -> #{num} ({url})")

    # Pass 2: resolve clickable `#number` links across newly created (or all if --update-existing).
    to_refresh = [
        item
        for item in target_issues
        if update_existing or item["key"] in created_keys
    ]
    print(f"\n[4/4] Issues Pass 2 - Resolve #number cross-links ({len(to_refresh)} issues)")
    for item in to_refresh:
        key = item["key"]
        num = key_to_num[key]
        body = render_issue_body(item, key_to_num, key_to_title)
        body_file = write_temp_body(body)
        try:
            cmd = [
                "gh",
                "issue",
                "edit",
                str(num),
                "--repo",
                repo,
                "--body-file",
                str(body_file),
            ]
            if update_existing:
                cmd.extend(["--title", item["title"]])
                cmd.extend(["--milestone", milestone_by_code[item["milestone_code"]]])
                for lb in item["labels"]:
                    cmd.extend(["--add-label", lb])
            run_cmd(cmd)
        finally:
            body_file.unlink(missing_ok=True)
        print(f"  [linked] {key} -> #{num}")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Sync ReproAgent milestones, labels, and issues via GitHub CLI."
    )
    parser.add_argument(
        "--manifest",
        type=Path,
        default=DEFAULT_MANIFEST,
        help="Path to issues-manifest.json",
    )
    parser.add_argument(
        "--repo",
        type=str,
        default=None,
        help="Target GitHub repository in OWNER/REPO format (default: auto-detect origin)",
    )
    parser.add_argument(
        "--milestones",
        nargs="+",
        choices=["M0", "M1", "M2", "M3"],
        default=None,
        help="Only sync issues in the specified milestone codes (e.g. --milestones M0 M1)",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Validate manifest and print planned actions without calling GitHub API",
    )
    parser.add_argument(
        "--update-existing",
        action="store_true",
        help="Also update title, milestone, labels, and body of already-created issues",
    )
    return parser.parse_args()


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if hasattr(sys.stderr, "reconfigure"):
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")

    args = parse_args()
    data = load_and_validate_manifest(args.manifest)
    repo = args.repo or detect_repo()
    selected = set(args.milestones) if args.milestones else None

    print(f"Manifest valid: {args.manifest.relative_to(REPO_ROOT)}")
    print(f"Target repo:    {repo}")
    print(f"Stage filter:   {', '.join(sorted(selected)) if selected else 'ALL (M0-M3)'}")
    print(f"Mode:           {'DRY-RUN' if args.dry_run else 'LIVE APPLY'}")

    if not args.dry_run:
        ensure_gh_ready()

    sync_labels(repo, data["labels"], dry_run=args.dry_run)
    sync_milestones(repo, data["milestones"], dry_run=args.dry_run)
    sync_issues(
        repo,
        data,
        selected,
        dry_run=args.dry_run,
        update_existing=args.update_existing,
    )
    print("\nDone.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)
