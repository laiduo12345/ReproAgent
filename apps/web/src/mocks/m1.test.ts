// @vitest-environment node
import { beforeAll, afterAll, expect, it } from "vitest";
import { setupServer } from "msw/node";
import { handlers } from "./handlers";
import type { Schema } from "../api/contracts";
import { goalReference } from "../api/contracts";
import type { GoalEdit } from "../api/preview";
import { taskFor } from "./fixtures";
const server = setupServer(...handlers);
beforeAll(() => server.listen({ onUnhandledFrame: "error" }));
afterAll(() => server.close());
const base = "http://localhost/api";
const get = async <T>(path: string): Promise<T> =>
  (await fetch(base + path)).json();
const post = (path: string, body: unknown) =>
  fetch(base + path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
async function prepared() {
  const task: Schema["TaskDetail"] = await (
    await post("/tasks", { prompt: "M1 CSV 样本" })
  ).json();
  await post(`/mock/tasks/${task.id}/advance`, {
    action: "prepare_goal",
    expected_revision: task.revision,
  });
  return get<Schema["TaskDetail"]>(`/tasks/${task.id}`);
}
function edits(goal: Schema["GoalCardVersion"]): GoalEdit {
  return {
    goal: goal.goal,
    observed_behavior: goal.observed_behavior,
    expected_behavior: {
      ...goal.expected_behavior,
      value: "保持 Int64 和缺失值",
    },
    acceptance_criteria: goal.acceptance_criteria,
    environment: goal.environment,
    budget: { ...goal.budget, max_cost_usd_micros: 250000 },
    research_mode: "auto_discover",
    specified_solution: null,
  };
}
it("creates a new reviewed goal version; stale and concurrent saves cannot replace it", async () => {
  const task = await prepared(),
    path = `/tasks/${task.id}`;
  const original = await get<Schema["GoalCardVersion"]>(`${path}/goal`);
  const body = { expected_revision: task.revision, edit: edits(original) };
  const saves = await Promise.all([
    post(`/mock/tasks/${task.id}/goal`, body),
    post(`/mock/tasks/${task.id}/goal`, body),
  ]);
  expect(saves.map((response) => response.status).sort()).toEqual([200, 409]);
  const saved = await get<Schema["GoalCardVersion"]>(`${path}/goal`);
  expect(saved.version).toBe(original.version + 1);
  expect(saved.content_hash).not.toBe(original.content_hash);
  expect(saved.environment).toEqual(original.environment);
  expect(saved.observed_behavior).toEqual(original.observed_behavior);
  expect(
    (
      await post(`${path}/goal/confirm`, {
        reviewed: goalReference(original),
        expected_revision: task.revision,
      })
    ).status,
  ).toBe(409);
  const messages = await get<Schema["TaskMessage"][]>(`${path}/messages`);
  expect(
    messages.some((message) =>
      saved.expected_behavior.source_refs.includes(message.message_id),
    ),
  ).toBe(true);
});
it("binds explicit text confirmation to the same saved version and freezes edits", async () => {
  const task = await prepared(),
    path = `/tasks/${task.id}`,
    goal = await get<Schema["GoalCardVersion"]>(`${path}/goal`);
  expect(
    (await post(`${path}/messages`, { text: "我可能确认目标" })).status,
  ).toBe(201);
  expect((await get<Schema["TaskDetail"]>(path)).status).toBe("WAITING_USER");
  expect(
    (
      await post(`${path}/messages`, {
        text: "确认目标",
        reviewed_goal: {
          reviewed: { ...goalReference(goal), version: 99 },
          expected_revision: task.revision,
        },
      })
    ).status,
  ).toBe(409);
  expect(
    (
      await post(`${path}/messages`, {
        text: "确认目标",
        reviewed_goal: {
          reviewed: goalReference(goal),
          expected_revision: task.revision,
        },
      })
    ).status,
  ).toBe(201);
  const latest = await get<Schema["TaskDetail"]>(path);
  expect(latest.goal_version).toEqual(goalReference(goal));
  expect(taskFor(task.id)?.confirmations?.at(-1)?.channel).toBe("conversation");
  expect(
    (
      await post(`/mock/tasks/${task.id}/goal`, {
        edit: edits(goal),
        expected_revision: latest.revision,
      })
    ).status,
  ).toBe(409);
});
it("supports multiple candidates and validates cancellation against current revision", async () => {
  const task = await prepared(),
    path = `/tasks/${task.id}`,
    goal = await get<Schema["GoalCardVersion"]>(`${path}/goal`);
  const confirmed: Schema["ConfirmationResponse"] = await (
    await post(`${path}/goal/confirm`, {
      reviewed: goalReference(goal),
      expected_revision: task.revision,
    })
  ).json();
  const pending: Schema["TaskDetail"] = await (
    await post(`/mock/tasks/${task.id}/advance`, {
      action: "prepare_plan",
      expected_revision: confirmed.task.revision,
    })
  ).json();
  const plan = await get<Schema["PlanDraft"]>(`${path}/plan`);
  const running: Schema["ConfirmationResponse"] = await (
    await post(`${path}/plan/confirm`, {
      reviewed: plan.reference,
      expected_revision: pending.revision,
      selected_candidate_ids: plan.candidates
        .slice(0, 2)
        .map((candidate) => candidate.candidate_id),
    })
  ).json();
  const paused: Schema["TaskDetail"] = await (
    await post(`/mock/tasks/${task.id}/control`, {
      action: "pause",
      expected_revision: running.task.revision,
    })
  ).json();
  expect(paused.status).toBe("PAUSED");
  expect(
    (
      await post(`/mock/tasks/${task.id}/control`, {
        action: "cancel",
        expected_revision: running.task.revision,
      })
    ).status,
  ).toBe(409);
  const cancelled: Schema["TaskDetail"] = await (
    await post(`/mock/tasks/${task.id}/control`, {
      action: "cancel",
      expected_revision: paused.revision,
    })
  ).json();
  expect(cancelled.status).toBe("CANCELLED");
  expect((await get<Schema["RunProgress"]>(`${path}/progress`)).status).toBe(
    "CANCELLED",
  );
});
it("stores attachment contents and URLs with visible provenance and rejects unsupported inputs", async () => {
  const task = await prepared(),
    basePath = `/mock/tasks/${task.id}`;
  const before = await get<Schema["GoalCardVersion"]>(`/tasks/${task.id}/goal`);
  expect(
    (
      await post(`${basePath}/attachments`, {
        name: "sample.csv",
        text: "id\n1\n",
        size: 5,
      })
    ).status,
  ).toBe(201);
  expect(
    (
      await post(`${basePath}/attachments`, {
        name: "large.log",
        text: "x",
        size: 1048577,
      })
    ).status,
  ).toBe(422);
  expect(
    (await post(`${basePath}/import-url`, { url: "file:///etc/passwd" }))
      .status,
  ).toBe(422);
  expect(
    (
      await post(`${basePath}/import-url`, {
        url: "https://example.com/issue/1",
      })
    ).status,
  ).toBe(201);
  const messages = await get<Schema["TaskMessage"][]>(
    `/tasks/${task.id}/messages`,
  );
  expect(
    messages.some(
      (message) =>
        message.text.includes("sample.csv") && message.text.includes("id\n1"),
    ),
  ).toBe(true);
  expect(messages.at(-1)?.text).toContain("未检索");
  expect(
    await get<Schema["GoalCardVersion"]>(`/tasks/${task.id}/goal`),
  ).toEqual(before);
});
