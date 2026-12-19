"""Public summaries for research progress. Never include tool inputs or model output."""

import re
from typing import Literal, get_args

TOOL_SUMMARIES = {
    "acquire_input": "正在获取公开实验材料。",
    "inspect_input": "正在检查材料文件。",
    "process_input": "正在断网处理实验材料。",
    "select_input": "正在更新实验输入。",
    "search_public": "正在搜索公开资料。",
    "fetch_public": "正在阅读公开文档。",
    "read_artifact_slice": "正在读取已授权的附件。",
    "list_task_inputs": "正在查看授权附件清单。",
    "validate_plan_environment": "正在预检方案的执行环境。",
    "submit_clarification": "正在整理目标卡片。",
    "assess_failure": "正在分析执行失败原因。",
    "inspect_environment": "正在检查实验环境。",
    "update_goal_facts": "正在整理目标卡片。",
    "set_direction": "正在核对讨论方向。",
    "update_plan": "正在更新计划。",
    "list_dir": "正在浏览目录。",
    "read_log_slice": "正在回读日志。",
    "run_shell": "正在运行 Shell 命令。",
    "set_variable": "正在更新环境变量。",
    "reset_environment": "正在还原原始文件和依赖。",
    "finish_environment": "正在核对并锁定原始环境。",
    "delete_file": "正在删除文件。",
    "list_files": "正在列出沙箱文件。",
    "read_file": "正在读取沙箱文件。",
    "grep_files": "正在搜索沙箱文件。",
    "edit_file": "正在局部修改沙箱文件。",
    "finish_attempt": "正在检查修复结果。",
    "write_file": "正在写入沙箱文件。",
    "apply_patch": "正在应用修复补丁。",
    "export_diff": "正在检查修复差异。",
    "exec_cmd": "正在运行沙箱命令。",
    "submit_plan": "正在校验研究方案。",
    "finish_repair": "正在检查修复结果。",
    "report_blocker": "正在核对阻塞原因。",
}

ResearchAuditTool = Literal[
    "acquire_input", "inspect_input", "process_input", "select_input",
    "search_public", "fetch_public", "inspect_environment", "read_artifact_slice",
    "list_task_inputs", "validate_plan_environment", "update_goal_facts", "set_direction",
    "update_plan", "unknown",
]
_AUDIT = re.compile(
    r"research (" + "|".join(map(re.escape, get_args(ResearchAuditTool))) + r") (completed|denied|failed)"
)
_NOTICES = {
    "research_intent": ("round", "核对用户要求、引用方案和实验输入。"),
    "research_collect": ("round", "正在检索与目标相关的公开资料。"),
    "research_environment": ("round", "正在预检本机镜像、Python 版本和离线依赖。"),
    "research_replan": ("round", "运行环境预检未通过，正在重新规划。"),
    "research_generate": ("round", "根据现有证据拟定方案与验证步骤。"),
    "research_validate": ("round", "正在核对方案前置条件和执行范围。"),
    "research_source": ("source", "已记录一条公开来源。"),
    "research_degraded": ("degraded", "部分公开来源不可用，继续使用已取得的资料。"),
    "research_empty": ("empty", "本轮未取得可用公开资料。"),
    "research_failed": ("lookup_failed", "公开资料检索失败。"),
}
_COUNTED_NOTICES = {
    "research_round": ("round", re.compile(r"补充检索第 [1-9][0-9]* 轮")),
    "research_feedback_reason": (
        "feedback_summary", re.compile(
            r"补研依据：(?:旧稿第 [1-9][0-9]* 项(?:按用户要求保留|沿用适用方案|按补充条件排除)"
            r"|新版第 [1-9][0-9]* 项(?:由公开证据支持|由现有条件推导))"
        ),
    ),
    "research_feedback_summary": (
        "feedback_summary", re.compile(r"补研方案：新增 [0-9]+，保留 [0-9]+，排除 [0-9]+"),
    ),
}


def research_progress(kind: str, message: str, job_id: str | None) -> dict | None:
    payload = {"job_id": job_id, "stage": "research"}
    if kind == "tool_start" and (
        message in TOOL_SUMMARIES.values() or re.fullmatch(r"计划进度：已完成 [0-9]{1,2}/[0-9]{1,2} 步。", message)
    ):
        return {**payload, "kind": "round", "summary": message}
    if kind == "tool_audit":
        match = _AUDIT.fullmatch(message)
        # Legacy logs have no job identifier. Only the exact gateway format identifies them.
        if job_id is None and match is None:
            return None
        return {
            **payload, "kind": "tool", "summary": "研究工具调用已记录。",
            "tool": match[1] if match else None, "outcome": match[2] if match else None,
        }
    if notice := _NOTICES.get(kind):
        category, summary = notice
        return {**payload, "kind": category, "summary": summary}
    if counted := _COUNTED_NOTICES.get(kind):
        category, pattern = counted
        if pattern.fullmatch(message):
            return {**payload, "kind": category, "summary": message}
    return None
