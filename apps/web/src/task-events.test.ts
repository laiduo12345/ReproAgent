import { expect, it } from "vitest";
import type { TaskEvent } from "./api/contracts";
import { checkEvent, TaskEventBuffer } from "./task-events";

function log(index: number): TaskEvent {
  const seq = 3 * index + 1;
  return {
    event_id: "event-" + seq, seq, task_id: "active", run_id: "run-52",
    type: "log", timestamp: "2026-12-14T04:00:00Z", payload: { message: "line " + index },
  };
}

it("matches every event ID in the server snapshot after overlapping pages, gaps and reconnects", () => {
  const history = Array.from({ length: 10_501 }, (_, i) => log(i));
  const replay = new TaskEventBuffer();
  const deliver = (rows: TaskEvent[]) => {
    for (const row of rows) replay.add(checkEvent(row, "active"));
    return replay.flush();
  };
  deliver(history.slice(0, 50));
  deliver(history.slice(50, 200));
  // A page completes after the first stream broke. Reconnection covers all
  // later events and repeats the last accepted frame, including old pages.
  deliver(history.slice(45, 145));
  deliver(history.slice(199, 5050));
  deliver(history.slice(140, 250));
  deliver(history.slice(5049));
  const rows = deliver(history.slice(-5));
  expect(rows.map((e) => e.event_id)).toEqual(history.map((e) => e.event_id));
  expect(new Set(rows.map((e) => e.event_id)).size).toBe(history.length);
  expect(deliver(history)).toBe(rows);
});

it("merges a late historical page into the middle of a live batch", () => {
  const replay = new TaskEventBuffer();
  for (const i of [1, 4, 9]) replay.add(log(i));
  const previous = replay.flush();
  for (const i of [8, 3, 4, 2, 7, 5, 6]) replay.add(log(i));
  expect(replay.flush().map((e) => e.seq)).toEqual([4, 7, 10, 13, 16, 19, 22, 25, 28]);
  expect(previous).toHaveLength(3);
});

it("rejects other tasks, broken log records and malformed research audits", () => {
  expect(() => checkEvent(log(1), "other")).toThrow();
  for (const change of [
    { seq: 0 }, { timestamp: "unknown" }, { event_id: "" }, { run_id: null },
    { type: "research.progress", run_id: null, payload: {
      kind: "tool", stage: "research", job_id: "job", tool: "unexpected", summary: "secret",
    } },
  ]) {
    expect(() => checkEvent({ ...log(1), ...change } as TaskEvent, "active")).toThrow();
  }
});

it("accepts the UC-02 two-round event sequence without opening the research vocabulary", () => {
  const kinds = ["round", "tool", "round", "tool", "source", "feedback_summary"];
  const rows = kinds.map((kind, index) => ({
    ...log(index), type: "research.progress", run_id: null,
    payload: { stage: "research", job_id: "job", kind, summary: "公开摘要" },
  } as TaskEvent));
  const replay = new TaskEventBuffer();
  for (const row of [...rows.slice(0, 3), ...rows.slice(2)]) replay.add(checkEvent(row, "active"));
  expect(replay.flush()).toEqual(rows);
  for (const change of [{ run_id: "unexpected" }, { payload: { ...rows[0].payload, kind: "toString" } }]) {
    expect(() => checkEvent({ ...rows[0], ...change } as TaskEvent, "active")).toThrow();
  }
});
