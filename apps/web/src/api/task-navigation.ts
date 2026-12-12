import type { Schema } from "./contracts";

export function taskPath(task: Schema["TaskSummary"]) {
  const stage =
    task.status === "COMPLETED"
      ? "report"
      : task.waiting_reason === "research_followup" ||
          (task.waiting_reason === "budget_exhausted" && task.research_status === "budget_exhausted") ||
          (task.status === "FAILED" && task.research_status === "failed")
        ? "research"
      : ["EXECUTING", "PAUSED", "CANCELLING", "CANCELLED", "FAILED"].includes(
            task.status,
          )
        ? "execution"
        : task.status === "RESEARCHING" ||
            task.waiting_reason === "confirm_package"
          ? "research"
          : task.waiting_reason && task.waiting_reason !== "confirm_goal"
            ? "execution"
            : "chat";
  return `/tasks/${encodeURIComponent(task.id)}/${stage}`;
}

export function taskActionLabel(task: Schema["TaskSummary"]) {
  if (task.status === "COMPLETED") return "查看报告";
  if (task.waiting_reason === "confirm_goal") return "审阅目标";
  if (task.waiting_reason === "confirm_package") return "审阅方案";
  if (task.waiting_reason === "research_followup" || task.research_status === "budget_exhausted" ||
      task.research_status === "failed") return "查看研究结果";
  if (task.status === "WAITING_USER") return "处理决策";
  if (task.status === "RESEARCHING") return "查看研究";
  if (
    ["EXECUTING", "PAUSED", "CANCELLING", "CANCELLED", "FAILED"].includes(
      task.status,
    )
  )
    return "查看进度";
  return "进入对话";
}
