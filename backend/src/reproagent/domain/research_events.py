"""Public summaries for research progress. Never include tool inputs or model output."""

import re

_AUDIT = re.compile(r"research (search_public|fetch_public|read_artifact_slice|unknown) (completed|denied|failed)")
_NOTICES = {
    "research_source": ("source", "已记录一条公开来源。"),
    "research_degraded": ("degraded", "部分公开来源不可用，继续使用已取得的资料。"),
    "research_empty": ("empty", "本轮未取得可用公开资料。"),
    "research_failed": ("lookup_failed", "公开资料检索失败。"),
}


def research_progress(kind: str, message: str, job_id: str | None) -> dict | None:
    payload = {"job_id": job_id, "stage": "research"}
    if kind == "tool_audit":
        match = _AUDIT.fullmatch(message)
        # Legacy logs have no job identifier. Only the exact gateway format identifies them.
        if job_id is None and match is None:
            return None
        return {
            **payload, "kind": "tool", "summary": "研究工具调用已记录。",
            "tool": match[1] if match else None, "outcome": match[2] if match else None,
        }
    notice = _NOTICES.get(kind)
    if notice is None:
        return None
    category, summary = notice
    return {**payload, "kind": category, "summary": summary}
