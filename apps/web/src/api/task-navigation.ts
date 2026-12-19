import type { Schema } from "./contracts";

function showResearchResult(task: Schema["TaskSummary"]) {
  return (
    task.waiting_reason === "research_followup" ||
    (task.waiting_reason === "budget_exhausted" && task.research_status === "budget_exhausted") ||
    (task.status === "FAILED" && task.research_status === "failed") ||
    (["COMPLETED", "FAILED"].includes(task.status) && task.research_status === "analyzed")
  );
}

export function taskStage(task: Schema["TaskSummary"] & Pick<Schema["TaskDetail"], "controls">) {
  if (task.status === "PAUSED" && task.controls?.resume_stage === "RESEARCHING") return "research";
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

export function taskPath(task: Schema["TaskSummary"]) {
  return `/tasks/${encodeURIComponent(task.id)}/${taskStage(task)}`;
}

export function taskActionLabel(task: Schema["TaskSummary"]) {
  if (showResearchResult(task)) return task.research_status === "analyzed" ? "继续研究对话" : "查看研究结果";
  if (task.status === "COMPLETED") return "查看报告";
  if (task.waiting_reason === "confirm_goal") return "审阅目标";
  if (task.waiting_reason === "confirm_package") return "审阅方案";
  if (task.status === "WAITING_USER") return "处理决策";
  if (task.status === "RESEARCHING") return "查看研究";
  if (["EXECUTING", "PAUSED", "CANCELLING", "CANCELLED", "FAILED"].includes(task.status))
    return "查看进度";
  return "进入对话";
}
