import type { Schema, TaskEvent, TaskStatus } from "./api/contracts";

const researchKinds = {
  tool: true, source: true, degraded: true, empty: true, lookup_failed: true,
  round: true, feedback_summary: true,
} satisfies Record<Schema["ResearchProgressPayload"]["kind"], true>;

export const researchToolLabels = {
  acquire_input: "获取公开材料", inspect_input: "检查材料文件",
  process_input: "断网处理材料", select_input: "选择实验输入",
  search_public: "检索公开资料", fetch_public: "读取公开网页",
  list_task_inputs: "查看附件清单", validate_plan_environment: "预检执行环境",
  inspect_environment: "检查运行环境", read_artifact_slice: "读取文件片段",
  update_plan: "更新计划", update_goal_facts: "更新目标信息", set_direction: "确定讨论方向",
  unknown: "未知操作",
} satisfies Record<NonNullable<Schema["ResearchProgressPayload"]["tool"]>, string>;

export function isTerminal(status: TaskStatus) {
  return status === "COMPLETED" || status === "CANCELLED" || status === "FAILED";
}

export function isCurrentEnd(event: TaskEvent, task: Schema["TaskDetail"]) {
  return event.type === "task.status_changed" &&
    isTerminal(event.payload.status) &&
    event.payload.revision >= task.revision &&
    (event.run_id == null || event.run_id === task.latest_run_id);
}

// Validate both network paths before advancing a cursor or rendering a payload.
export function checkEvent(event: TaskEvent, taskId: string): TaskEvent {
  if (
    event?.task_id !== taskId || !event.event_id || typeof event.event_id !== "string" ||
    !Number.isSafeInteger(event.seq) || event.seq < 1 ||
    typeof event.timestamp !== "string" || !Number.isFinite(Date.parse(event.timestamp)) ||
    !event.payload || typeof event.payload !== "object" ||
    (event.run_id != null && typeof event.run_id !== "string")
  ) throw new Error("无效的任务事件");

  switch (event.type) {
    case "research.progress":
      if (event.run_id == null && typeof event.payload.summary === "string" &&
          (event.payload.job_id === null || typeof event.payload.job_id === "string") &&
          event.payload.stage === "research" &&
          typeof event.payload.kind === "string" && Object.hasOwn(researchKinds, event.payload.kind) &&
          (event.payload.tool == null ||
            (typeof event.payload.tool === "string" && Object.hasOwn(researchToolLabels, event.payload.tool))) &&
          (event.payload.outcome == null || ["completed", "denied", "failed"].includes(event.payload.outcome))) return event;
      break;
    case "research.outcome":
      if (event.run_id == null && typeof event.payload.job_id === "string") return event;
      break;
    case "log": {
      if (!event.run_id || typeof event.payload.message !== "string") break;
      const a = event.payload.activity;
      if (a == null) return event;
      if (event.payload.channel === "system" && typeof a.kind === "string" && a.kind &&
          typeof a.step_id === "string" && a.step_id && typeof a.group_id === "string" && a.group_id &&
          ["started", "completed", "warning", "denied", "failed", "skipped", "info"].includes(a.status) &&
          (a.stage == null || ["environment_setup", "baseline_reproduction", "solution_execution",
            "independent_verification", "report"].includes(a.stage)) &&
          [a.attempt_id, a.candidate_id, a.candidate_title, a.log_artifact_id].every(x => x == null || typeof x === "string") &&
          [a.exit_code, a.elapsed_ms, a.passed, a.total, a.candidate_index, a.candidate_count]
            .every(n => n == null || Number.isSafeInteger(n)) &&
          (a.recheck == null || typeof a.recheck === "boolean") &&
          (a.verdict == null || ["VERIFIED_CONDITIONAL", "REPRODUCED_UNRESOLVED", "NOT_REPRODUCED",
            "INCONCLUSIVE", "ENVIRONMENT_UNSUPPORTED"].includes(a.verdict))) return event;
      // A newer or malformed optional annotation must not break raw log replay.
      return { ...event, payload: { ...event.payload, activity: null } };
    }
    case "execution.stage_changed":
    case "report.ready":
      if (event.run_id) return event;
      break;
    case "model.changed":
      if (Number.isSafeInteger(event.payload.revision) && ["research", "execution"].includes(event.payload.role)) return event;
      break;
    case "task.status_changed":
      if (Number.isSafeInteger(event.payload.revision)) return event;
      break;
    case "goal.updated":
    case "plan.updated":
      if (event.payload.version && Number.isSafeInteger(event.payload.version.version)) return event;
      break;
    case "message.added":
      if (typeof event.payload.message_id === "string") return event;
  }
  throw new Error("无效的任务事件内容");
}

// Keep a stable index for the lifetime of one task. History can arrive after a
// newer live event. Sequence gaps across tasks never imply missing events.
export class TaskEventBuffer {
  private readonly seen = new Set<string>();
  private pending: TaskEvent[] = [];
  private rows: TaskEvent[] = [];

  add(event: TaskEvent) {
    if (this.seen.has(event.event_id)) return false;
    this.seen.add(event.event_id);
    this.pending.push(event);
    return true;
  }

  flush() {
    if (!this.pending.length) return this.rows;
    const batch = this.pending.sort((a, b) => a.seq - b.seq);
    this.pending = [];
    if (!this.rows.length || this.rows.at(-1)!.seq < batch[0].seq) {
      this.rows = this.rows.concat(batch);
    } else {
      const merged: TaskEvent[] = [];
      let index = 0;
      for (const row of this.rows) {
        while (index < batch.length && batch[index].seq < row.seq) merged.push(batch[index++]);
        merged.push(row);
      }
      this.rows = merged.concat(batch.slice(index));
    }
    return this.rows;
  }
}
