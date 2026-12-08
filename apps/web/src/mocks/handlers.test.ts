// @vitest-environment node
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { setupServer } from "msw/node";
import { handlers } from "./handlers";
import {
  mergeEvents,
  taskStatuses,
  type DemoTask,
  type EventPage,
} from "../api/demo";
const server = setupServer(...handlers);
beforeAll(() => server.listen({ onUnhandledFrame: "error" }));
afterAll(() => server.close());
const base = "http://localhost/api/tasks";
describe("M0 provisional mock contract", () => {
  it("covers all task and waiting states without treating queueing as a task status", async () => {
    const tasks: DemoTask[] = await (await fetch(base)).json();
    expect(new Set(tasks.map((task) => task.status))).toEqual(
      new Set(taskStatuses),
    );
    expect(
      tasks
        .filter((task) => task.status === "WAITING_USER")
        .map((task) => task.waiting_reason),
    ).toEqual([
      "confirm_goal",
      "confirm_package",
      "budget_exhausted",
      "plan_change",
      "recovery_uncertain",
    ]);
    expect((await fetch(`${base}/missing`)).status).toBe(404);
  });
  it("paginates events and deduplicates overlap with live delivery", async () => {
    const first: EventPage = await (
      await fetch(`${base}/demo-4/events?limit=3`)
    ).json();
    const second: EventPage = await (
      await fetch(`${base}/demo-4/events?cursor=${first.next_cursor}&limit=3`)
    ).json();
    expect(second.next_cursor).toBeNull();
    expect(
      mergeEvents([...second.items, ...first.items], first.items).map(
        (item) => item.seq,
      ),
    ).toEqual([1, 2, 3, 4, 5, 6]);
    expect((await fetch(`${base}/demo-4/events?cursor=-1`)).status).toBe(400);
  });
  it("resumes SSE by sequence or Last-Event-ID", async () => {
    const url = `${base}/demo-4/events/stream`;
    const response = await fetch(`${url}?after_seq=3`);
    expect(response.headers.get("content-type")).toContain("text/event-stream");
    const body = await response.text();
    expect(body).toContain("id: demo-4-event-4");
    expect(body).not.toContain("id: demo-4-event-3");
    const resumed = await (
      await fetch(url, { headers: { "Last-Event-ID": "demo-4-event-5" } })
    ).text();
    expect(resumed).toContain("id: demo-4-event-6");
    expect(resumed).not.toContain("id: demo-4-event-5");
  });
});
