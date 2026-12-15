// @vitest-environment node
import { afterAll, beforeAll, describe, expect, it } from "vitest";
import { setupServer } from "msw/node";
import type { Schema, TaskEvent } from "../api/contracts";
import { TaskEventBuffer } from "../task-events";
import type { DemoAction } from "../api/demo";
import { handlers } from "./handlers";

const server = setupServer(...handlers);
beforeAll(() => server.listen({ onUnhandledFrame: "error" }));
afterAll(() => server.close());

const base = "http://localhost/api";
function post(path: string, body: unknown, scope?: string) {
  return fetch(`${base}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...(scope && { "X-ReproAgent-Consent": scope }) },
    body: JSON.stringify(body),
  });
}

async function read<T>(request: Promise<Response>, status = 200): Promise<T> {
  const response = await request;
  expect(response.status).toBe(status);
  return response.json();
}

async function approvedTask(body: Schema["TaskCreateRequest"]) {
  const before = await get<Schema["TaskSummary"][]>("/tasks");
  const { detail } = await read<Schema["ApiError"]>(post("/tasks", body), 403);
  expect(detail.code).toBe("outbound_consent_required");
  expect(await get("/tasks")).toEqual(before);
  return read<Schema["TaskDetail"]>(post("/tasks", body, detail.scope!), 201);
}

const get = <T>(path: string) => read<T>(fetch(`${base}${path}`));
const advance = (id: string, expected_revision: number, action: DemoAction) =>
  post(`/mock/tasks/${id}/advance`, { expected_revision, action });

async function readFrames(response: Response, count: number) {
  const reader = response.body!.getReader();
  const decoder = new TextDecoder();
  let body = "";
  while ((body.match(/^id:/gm)?.length ?? 0) < count) {
    const { done, value } = await reader.read();
    if (done) break;
    body += decoder.decode(value, { stream: true });
  }
  await reader.cancel();
  return body;
}

describe("M0 OpenAPI mock contract", () => {
  it("keeps all task and waiting states and serves dashboard and list filters", async () => {
    const tasks = await get<Schema["TaskSummary"][]>("/tasks");
    expect(new Set(tasks.map(({ status }) => status))).toEqual(new Set([
      "CREATED", "WAITING_USER", "RESEARCHING", "EXECUTING", "PAUSED",
      "CANCELLING", "CANCELLED", "COMPLETED", "FAILED",
    ]));
    expect(tasks.filter((task) => task.status === "WAITING_USER").map((task) => task.waiting_reason))
      .toEqual(["confirm_goal", "confirm_package", "budget_exhausted", "plan_change", "recovery_uncertain", "research_followup"]);
    expect(await get<Schema["TaskSummary"][]>("/tasks?search=DEMO-4&status=EXECUTING"))
      .toMatchObject([{ id: "demo-4" }]);
    expect(await get<Schema["TaskSummary"][]>("/tasks?search=DEMO-4&status=FAILED")).toEqual([]);
    expect(await get<Schema["DashboardSummary"]>("/dashboard/summary")).toMatchObject({
      waiting_confirmation: 2, executing: 1, queued: 0, sandbox_usage: { used: 1, capacity: 4 },
    });
    expect((await fetch(`${base}/tasks/missing`)).status).toBe(404);
  });

  it("creates a task, sends text, and keeps the message reference in history", async () => {
    const prompt = "保留空值\n运行环境：pandas 2.2.3";
    const task = await approvedTask({ prompt });
    const path = `/tasks/${task.id}`;
    expect(task).toMatchObject({ status: "CREATED", title: "保留空值", revision: 0 });
    expect(await get(`${path}/progress`)).toBeNull();
    expect((await fetch(`${base}${path}/goal`)).status).toBe(404);
    expect((await post(`${path}/messages`, { text: "" })).status).toBe(422);
    const message = await read<Schema["TaskMessage"]>(post(`${path}/messages`, { text: "新增样本" }), 201);
    const grant = await get("/tasks/" + task.id + "/consent");
    expect(grant).toMatchObject({ state: "active", used: 2, limit: 20 });
    expect(JSON.stringify(grant)).not.toContain("保留空值");
    expect(await get(`${path}/messages`)).toMatchObject([{ text: prompt }, message]);
    expect((await get<Schema["EventPage"]>(`${path}/events`)).items.at(-1)).toMatchObject({
      type: "message.added", payload: { message_id: message.message_id },
    });
  });

  it("rejects stale grants and blocks further imports when the grant is exhausted", async () => {
    expect((await post("/tasks", {}, "obsolete")).status).toBe(403);
    const { id } = await approvedTask({});
    const path = "/tasks/" + id;
    for (let i = 0; i < 20; i++) {
      expect((await post(path + "/messages", { text: "demo" })).status).toBe(201);
    }
    expect((await post(path + "/imports", { url: "https://github.com/example/demo/issues/1" })).status).toBe(403);
    expect(await get(path + "/consent")).toMatchObject({ state: "exhausted", used: 20 });
    expect(await get(path + "/messages")).toHaveLength(20);
    expect(await get("/tasks/demo-flow/consent")).toEqual({ state: "offline" });
  });

  it("binds both confirmations to the reviewed version and handles conflicting submissions", async () => {
    const { id } = await approvedTask({});
    const path = `/tasks/${id}`;
    expect((await advance(id, 0, "prepare_goal")).status).toBe(200);
    const goal = await get<Schema["GoalCardVersion"]>(`${path}/goal`);
    const reviewed = { object_id: goal.goal_id, version: goal.version, content_hash: goal.content_hash };
    const body = { reviewed, expected_revision: 1 };
    for (const stale of [
      { ...body, expected_revision: 0 },
      { ...body, reviewed: { ...reviewed, version: goal.version + 1 } },
      { ...body, reviewed: { ...reviewed, content_hash: "0".repeat(64) } },
      { ...body, reviewed: { ...reviewed, object_id: "another-goal" } },
    ]) {
      expect(await read<Schema["ApiError"]>(post(`${path}/goal/confirm`, stale), 409))
        .toMatchObject({ detail: { code: "stale_confirmation" } });
    }
    const attempts = await Promise.all([post(`${path}/goal/confirm`, body), post(`${path}/goal/confirm`, body)]);
    expect(attempts.map((response) => response.status).sort()).toEqual([200, 409]);
    const goalConfirmation: Schema["ConfirmationResponse"] = await attempts.find((response) => response.ok)!.json();
    expect(goalConfirmation).toMatchObject({
      task: { status: "RESEARCHING", revision: 2, goal_version: reviewed },
      confirmation: { target: reviewed, target_kind: "goal", channel: "button" },
    });
    expect((await advance(id, 2, "prepare_plan")).status).toBe(200);
    const plan = await get<Schema["PlanDraft"]>(`${path}/plan`);
    const selection = { reviewed: plan.reference, expected_revision: 3 };
    expect((await post(`${path}/plan/confirm`, { ...selection, selected_candidate_ids: [] })).status).toBe(422);
    expect(await read<Schema["ApiError"]>(post(`${path}/plan/confirm`, {
      ...selection, reviewed: { ...plan.reference, content_hash: "0".repeat(64) },
      selected_candidate_ids: [plan.candidates[0].candidate_id],
    }), 409)).toMatchObject({ detail: { code: "stale_confirmation" } });
    expect(await read<Schema["ApiError"]>(
      post(`${path}/plan/confirm`, { ...selection, selected_candidate_ids: ["missing"] }), 409,
    )).toMatchObject({ detail: { code: "confirmation_conflict" } });
    const result = await read<Schema["ConfirmationResponse"]>(post(`${path}/plan/confirm`, {
      ...selection, selected_candidate_ids: [plan.candidates[0].candidate_id],
    }));
    expect(result.task).toMatchObject({ status: "EXECUTING", revision: 4, goal_version: reviewed });
    expect(result.confirmation).toMatchObject({ target_kind: "package", target: result.task.package_version });
    expect(result.task.package_version?.object_id).toBe(plan.reference.object_id);
    expect(result.task.package_version?.content_hash).not.toBe(plan.reference.content_hash);
    expect(await get(`${path}/progress`)).toMatchObject({ run_id: result.task.latest_run_id, status: "RUNNING" });
    expect((await advance(id, 4, "pause")).status).toBe(200);
    expect((await advance(id, 4, "resume")).status).toBe(409);
    expect((await advance(id, 5, "resume")).status).toBe(200);
    expect((await advance(id, 6, "complete")).status).toBe(200);
    expect(await get(`${path}/runs/${result.task.latest_run_id}/report`))
      .toMatchObject({ verification: { verdict: "VERIFIED_CONDITIONAL" } });
    const history = await get<Schema["EventPage"]>(`${path}/events`);
    expect(new Set(history.items.map(({ type }) => type))).toEqual(new Set([
      "message.added", "task.status_changed", "goal.updated", "plan.updated",
      "execution.stage_changed", "log", "report.ready", "research.progress",
    ]));
  });

  it("separates acceptance, publication and explicit authorization and replays a single receipt", async () => {
    const path = "/tasks/waiting-0";
    const old = await get<Schema["PlanDraft"]>(path + "/plan");
    const body: Schema["ResearchFeedback"] = {
      action: "research", command_id: "uc02", expected_revision: 0, feedback: "保留第一项，再找兼容 pandas 1.5 的方案",
      draft_version: old.reference, goal_version: old.goal_version, keep_candidate_ids: [old.candidates[0].candidate_id],
    };
    const send = (input = body) => post(path + "/research/feedback", input);
    const receipt = await read<Schema["ResearchReceipt"]>(send());
    expect(receipt).toMatchObject({ status: "RESEARCHING", revision: 1, job_id: expect.any(String) });
    expect((await fetch(base + path + "/plan")).status).toBe(404);
    expect(await get(path + "/research/versions")).toMatchObject({ drafts: [{ confirmable: false, draft: old }] });
    expect((await send({ ...body, feedback: "其他要求" })).status).toBe(409);
    const choose = { reviewed: old.reference, expected_revision: 0, selected_candidate_ids: ["convert-int64"] };
    expect((await post(path + "/plan/confirm", choose)).status).toBe(409);
    await read(advance("waiting-0", 1, "prepare_plan"));
    expect(await read(send())).toEqual(receipt);
    expect(await get(path + "/messages")).toMatchObject([{ text: body.feedback }]);
    expect(await get(path + "/runs")).toEqual([]);
    expect(await get(path + "/research-outcome")).toMatchObject({ job_id: receipt.job_id, status: "reviewable" });
    const next = await get<Schema["PlanDraft"]>(path + "/plan");
    expect(next.reference.version).toBe(2);
    const current = { ...choose, expected_revision: 2, reviewed: next.reference };
    expect((await post(path + "/plan/confirm", current)).status).toBe(409);
    const confirmed = await read<Schema["ConfirmationResponse"]>(post(path + "/plan/confirm", {
      ...current, selected_candidate_ids: ["array-int64"],
    }));
    expect((await send({ ...body, command_id: "late", expected_revision: 2, draft_version: next.reference })).status).toBe(409);
    expect(await get(path + "/research/versions")).toMatchObject({
      drafts: [{ confirmable: false }, { draft: old, confirmable: false }],
      packages: [{ package: { selected_candidate_ids: ["array-int64"] }, run_ids: [confirmed.task.latest_run_id] }],
    });
  });

  it("accepts an answer only for the current unanswered job", async () => {
    const path = "/tasks/waiting-4";
    const result = await get<Schema["ResearchOutcome"]>(path + "/research-outcome");
    const task = await get<Schema["TaskDetail"]>(path);
    const body = { command_id: "response", expected_revision: task.revision, feedback: "pandas 1.5",
      action: "research", goal_version: task.goal_version, keep_candidate_ids: [] };
    const send = (research_job_id: string) => post(path + "/research/feedback", { ...body, research_job_id });
    expect((await send("old")).status).toBe(409);
    expect(await read(send(result.job_id))).toMatchObject({ status: "RESEARCHING" });
    await read(advance(task.id, 1, "prepare_plan"));
    expect(await get(path + "/plan")).toMatchObject({ goal_version: task.goal_version });
  });

  it("uses the same events for opaque pagination, SSE resume and deduplication", async () => {
    const path = "/tasks/demo-4/events";
    const first = await get<Schema["EventPage"]>(`${path}?limit=3`);
    const second = await get<Schema["EventPage"]>(`${path}?cursor=${first.next_cursor}&limit=3`);
    expect(second.next_cursor).toBeNull();
    expect((await fetch(`${base}${path}?cursor=unrecognized`)).status).toBe(400);
    expect((await fetch(`${base}${path}?limit=101`)).status).toBe(422);
    const response = await fetch(`${base}${path}/stream?after_seq=6`);
    expect(response.headers.get("content-type")).toContain("text/event-stream");
    const body = await readFrames(response, 3);
    const events = (body.match(/^id: .+\ndata: .+$/gm) ?? []).map((frame) => {
      const [id, data] = frame.split("\n");
      const event: TaskEvent = JSON.parse(data.slice(6));
      expect(id.slice(4)).toBe(event.event_id);
      return event;
    });
    expect(events.map(({ type }) => type)).toEqual(["execution.stage_changed", "log", "log"]);
    const remaining = await get<Schema["EventPage"]>(`${path}?cursor=${second.items.at(-1)?.event_id}`);
    expect(remaining.items).toEqual(events);
    const buffer = new TaskEventBuffer();
    for (const item of [...second.items, ...first.items, ...remaining.items, ...events]) buffer.add(item);
    expect(buffer.flush().map(({ seq }) => seq))
      .toEqual([1, 2, 3, 4, 5, 6, 7, 8, 9]);
    const resumed = await readFrames(await fetch(`${base}${path}/stream?after_seq=9`, {
      headers: { "Last-Event-ID": events[0].event_id },
    }), 2);
    expect(resumed).toContain(`id: ${events[1].event_id}\n`);
    expect(resumed).not.toContain(`id: ${events[0].event_id}\n`);
    expect((await fetch(`${base}/tasks/demo-flow/events/stream`, {
      headers: { "Last-Event-ID": events[0].event_id },
    })).status).toBe(400);
  });

  it("serves named downloads whose contents match the report references", async () => {
    const basePath = "/tasks/demo-8";
    const runPath = `${basePath}/runs/demo-8-run-1`;
    const report = await get<Schema["ReportResponse"]>(`${runPath}/report`);
    const doc = await get<{ task_id: string; run_id: string; attempts: { patch: Schema["ArtifactRef"] }[] }>(
      basePath + "/artifacts/" + report.report.artifact_id
    );
    expect(doc).toMatchObject({ task_id: "demo-8", run_id: report.run_id });
    expect(doc.attempts).toHaveLength(2);
    for (const [ref, endpoint, mediaType] of [
      ...doc.attempts.map(({ patch }) => [patch, basePath + "/artifacts/" + patch.artifact_id, "application/octet-stream"] as const),
      [report.report, `${basePath}/artifacts/${report.report.artifact_id}`, "application/octet-stream"],
      [report.reproduction_package!, `${runPath}/reproduction-package`, "application/zip"],
    ] as const) {
      const download = await fetch(`${base}${endpoint}`);
      expect(download.status).toBe(200);
      expect(download.headers.get("content-type")).toBe(mediaType);
      expect(download.headers.get("content-disposition")).toBe(`attachment; filename="${ref.artifact_id}"`);
      const bytes = await download.arrayBuffer();
      expect(bytes.byteLength).toBe(ref.size_bytes);
      const digest = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
      expect([...digest].map((byte) => byte.toString(16).padStart(2, "0")).join("")).toBe(ref.sha256);
    }
    expect((await fetch(`${base}${basePath}/runs/missing/report`)).status).toBe(404);
    expect((await fetch(`${base}${basePath}/artifacts/missing`)).status).toBe(404);
  });
});
