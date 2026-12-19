import { expect, it } from "vitest";
import type { Schema, TaskEvent, TaskStatus } from "./api/contracts";
import { executionView, projectExecution } from "./execution-timeline";
import { checkEvent, TaskEventBuffer } from "./task-events";

function log(seq: number, activity: Partial<Schema["ExecutionActivity"]>, message = "操作"): Schema["LogEvent"] {
  return {
    type: "log", run_id: "run", task_id: "task", seq, event_id: "event-" + seq,
    timestamp: new Date(seq * 1000).toISOString(),
    payload: { channel: "system", message, activity: {
      group_id: "env", step_id: "step-" + seq, stage: "environment_setup",
      kind: "stage", status: "started", ...activity,
    } },
  };
}
function view(events: TaskEvent[], status: TaskStatus = "EXECUTING") {
  return executionView(projectExecution(events), { status } as Schema["TaskDetail"]);
}

it("matches concurrent calls by step ID and reprojects identical state after SSE overlap", () => {
  const events = [
    log(1, {}), log(2, { kind: "read_file" }, "正在读取 a.py。"),
    log(3, { kind: "read_file" }, "正在读取 b.py。"),
    log(4, { kind: "read_file", step_id: "step-3", status: "completed" }),
    log(5, { kind: "read_file", step_id: "step-2", status: "denied" }),
  ];
  const buffer = new TaskEventBuffer();
  buffer.add(events[3]); buffer.flush();
  for (const event of events) buffer.add(checkEvent(event, "task"));
  const replay = buffer.flush();
  expect(view(replay)).toEqual(view(events));
  expect(view(events.slice(0, 4)).focus).toBe("正在读取 a.py。");
  expect(view(replay).groups[0].steps.slice(1).map(s => [s.title, s.tone]))
    .toEqual([["读取 a.py", "warn"], ["读取 b.py", "done"]]);
});

it("does not infer a verdict from the command exit code or merge repeated setup visits", () => {
  const baseline = { stage: "baseline_reproduction", group_id: "base" } as const;
  const events = [
    log(1, {}), log(2, baseline),
    log(3, { ...baseline, kind: "trigger", status: "info", exit_code: 1 }),
    log(4, { ...baseline, kind: "retry", status: "warning" }),
    log(5, { group_id: "env2" }),
    log(6, { ...baseline, group_id: "base2", kind: "baseline_result", status: "warning", verdict: "NOT_REPRODUCED" }),
  ];
  expect(view(events.slice(0, 3)).groups[1].tone).toBe("running");
  const result = view(events, "COMPLETED");
  expect(result.groups.map(g => g.id)).toEqual(["env", "base", "env2", "base2"]);
  expect(result.pipeline.map(p => p.state)).toEqual(["done", "warn", "skipped", "skipped"]);
});

it("keeps verification with its own attempt, resets navigation on the next one and skips frozen repairs", () => {
  const one = { stage: "solution_execution", group_id: "a", attempt_id: "a", candidate_id: "one",
    candidate_index: 1, candidate_count: 2, candidate_title: "方案标题" } as const;
  const verify = { ...one, stage: "independent_verification" } as const;
  const two = { ...one, group_id: "b", attempt_id: "b", candidate_index: 2, candidate_id: "two" };
  const events = [log(1, one), log(2, verify), log(3, { ...verify, kind: "attempt_result", status: "completed",
    verdict: "VERIFIED_CONDITIONAL" }), log(4, two)];
  expect(view(events).groups.map(g => g.tone)).toEqual(["done", "running"]);
  expect(view(events).pipeline[3].state).toBe("idle");
  const recheck = view([log(1, { ...one, recheck: true }), log(2, { ...verify, recheck: true })]);
  expect(recheck.pipeline[2].state).toBe("skipped");
  expect(recheck.pipeline[3].state).toBe("running");
});

it("does not leave stale spinners after pause, cancellation, or failure", () => {
  const events = [log(1, {}), log(2, { kind: "install" }, "正在安装依赖。")];
  for (const state of ["PAUSED", "WAITING_USER", "CANCELLING", "CANCELLED", "FAILED"] as const) {
    const result = view(events, state);
    expect(result.groups[0].tone).not.toBe("running");
    expect(result.groups[0].steps.some(s => s.tone === "running")).toBe(false);
    expect(result.focus).not.toMatch(/正在安装/);
  }
});

it("keeps old phase transitions navigable without inventing successful checks", () => {
  const phases = ["solution_execution", "independent_verification"] as const;
  const events = phases.map((stage, i): TaskEvent => ({
    ...log(i + 1, {}), type: "execution.stage_changed", payload: { stage, status: "RUNNING" },
  }));
  const result = executionView(projectExecution(events), { status: "COMPLETED" } as Schema["TaskDetail"],
    null, "VERIFIED_CONDITIONAL");
  expect(result.structured).toBe(false);
  expect(result.pipeline.slice(2).map(item => item.groupId)).toEqual(["event-1", "event-2"]);
  expect(result.groups.every(g => !g.steps.length && g.tone === "info")).toBe(true);
});

it("shows separate attempts but counts a repeated candidate only once", () => {
  const events = ["a", "b"].flatMap((id, i) => {
    const plan = { stage: "solution_execution", group_id: id, attempt_id: id, candidate_id: "one",
      candidate_index: 1, candidate_count: 1 } as const;
    return [log(i * 2 + 1, plan), log(i * 2 + 2, { ...plan, kind: "attempt_result",
      status: "completed", verdict: "VERIFIED_CONDITIONAL" })];
  });
  const result = view(events, "COMPLETED");
  expect(result.groups).toHaveLength(2);
  expect(result.subtitle).toBe("共 1 个方案 · 有条件通过 1 个");
});

it("keeps unrecognized activities and degrades invalid annotations to raw messages", () => {
  const unknown = log(1, { kind: "future_tool", status: "info" }, "扩展工具记录");
  expect(view([checkEvent(unknown, "task")]).groups[0].steps[0].title).toBe("扩展工具记录");
  const invalid = log(2, { candidate_index: 1.2 });
  expect(checkEvent(invalid, "task").payload).toEqual({ channel: "system", message: "操作", activity: null });
});
