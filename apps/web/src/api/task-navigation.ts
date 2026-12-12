import { isMock } from "./client";
import type { Schema } from "./contracts";

function showResearchResult(task: Schema["TaskSummary"]) {
  return (
    task.waiting_reason === "research_followup" ||
    (task.waiting_reason === "budget_exhausted" && task.research_status === "budget_exhausted") ||
    (task.status === "FAILED" && task.research_status === "failed")
  );
}

export function taskStage(task: Schema["TaskSummary"]) {
  if (showResearchResult(task)) return "research";
  return task.status === "COMPLETED"
    ? "report"
    : ["EXECUTING", "PAUSED", "CANCELLING", "CANCELLED", "FAILED"].includes(task.status)
      ? "execution"
      : task.status === "RESEARCHING" || task.waiting_reason === "confirm_package"
        ? "research"
        : task.waiting_reason && task.waiting_reason !== "confirm_goal"
          ? "execution"
          : "chat";
}

// Keep the stage marker independent of the temporary real-mode entry point.
export function taskPath(task: Schema["TaskSummary"]) {
  const stage = task.status === "COMPLETED" && !isMock ? "execution" : taskStage(task);
  return `/tasks/${encodeURIComponent(task.id)}/${stage}`;
}

export function taskActionLabel(task: Schema["TaskSummary"]) {
  if (task.status === "COMPLETED") return isMock ? "查看报告" : "查看执行记录";
  if (task.waiting_reason === "confirm_goal") return "审阅目标";
  if (task.waiting_reason === "confirm_package") return "审阅方案";
  if (showResearchResult(task)) return "查看研究结果";
  if (task.status === "WAITING_USER") return "处理决策";
  if (task.status === "RESEARCHING") return "查看研究";
  if (["EXECUTING", "PAUSED", "CANCELLING", "CANCELLED", "FAILED"].includes(task.status))
    return "查看进度";
  return "进入对话";
}
