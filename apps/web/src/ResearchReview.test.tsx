// @vitest-environment jsdom
import {
  afterAll,
  afterEach,
  beforeAll,
  beforeEach,
  expect,
  it,
  vi,
} from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { ResearchReview } from "./ResearchReview";
import type { Schema } from "./api/contracts";
import { sampleGoal, samplePlan } from "./mocks/pandas";

let task: Schema["TaskDetail"];
let plan: Schema["PlanDraft"] | null;
let goal: Schema["GoalCardVersion"];
let sent: Schema["PlanConfirmationRequest"][];
const server = setupServer(
  http.get("*/api/tasks/review-18", () => HttpResponse.json(task)),
  http.get("*/api/tasks/review-18/plan", () =>
    plan ? HttpResponse.json(plan) : new HttpResponse(null, { status: 404 }),
  ),
  http.get("*/api/tasks/review-18/goal", () => HttpResponse.json(goal)),
  http.post("*/api/tasks/review-18/plan/confirm", async ({ request }) => {
    sent.push((await request.json()) as Schema["PlanConfirmationRequest"]);
    task = {
      ...task,
      status: "EXECUTING",
      waiting_reason: null,
      revision: 5,
      latest_run_id: "run-18",
      package_version: { ...plan!.reference, content_hash: "c".repeat(64) },
    };
    return HttpResponse.json({ task });
  }),
);
beforeAll(() => {
  server.listen({ onUnhandledFrame: "error" });
  const fetch = globalThis.fetch;
  vi.stubGlobal("fetch", (input: RequestInfo | URL, init?: RequestInit) =>
    fetch(
      typeof input === "string"
        ? new URL(input, "http://localhost").href
        : input,
      init,
    ),
  );
});
beforeEach(() => {
  task = {
    id: "review-18",
    title: "CSV 审阅",
    status: "WAITING_USER",
    waiting_reason: "confirm_package",
    revision: 4,
    created_at: "2026-12-12T01:00:00Z",
    updated_at: "2026-12-12T01:00:00Z",
  };
  plan = samplePlan(task.id);
  plan.candidates[1] = {
    ...plan.candidates[1],
    evidence_ids: [],
    derivation: "根据错误类型推导出先读取再转换的方案。",
  };
  goal = sampleGoal(task.id);
  sent = [];
});
afterEach(() => {
  cleanup();
  server.resetHandlers();
});
afterAll(() => {
  server.close();
  vi.unstubAllGlobals();
});
function mount() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/research"]}>
        <Routes>
          <Route
            path="research"
            element={<ResearchReview taskId="review-18" />}
          />
          <Route
            path="/tasks/:id/execution"
            element={<h1>已进入执行阶段</h1>}
          />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return client;
}
const button = () =>
  screen.getByRole("button", { name: "确认资料包并开始实验" });
it("requires explicit selection and freezes every checked candidate with the displayed reference", async () => {
  mount();
  const boxes = await screen.findAllByRole("checkbox");
  expect(boxes.every((box) => !(box as HTMLInputElement).checked)).toBe(true);
  expect((button() as HTMLButtonElement).disabled).toBe(true);
  await userEvent.click(boxes[0]);
  await userEvent.click(boxes[1]);
  expect(screen.getByText("已选择 2 项方案")).toBeTruthy();
  await userEvent.click(button());
  await screen.findByRole("heading", { name: "已进入执行阶段" });
  expect(sent).toEqual([
    {
      reviewed: plan!.reference,
      expected_revision: 4,
      selected_candidate_ids: plan!.candidates.map(
        (candidate) => candidate.candidate_id,
      ),
    },
  ]);
});
it("labels citations, derivation and research mode; evidence navigation does not select a candidate", async () => {
  goal.research_mode = "specified";
  goal.specified_solution = "使用可空整数";
  mount();
  await screen.findAllByRole("checkbox");
  expect(screen.getByText("研究模式：验证指定方案")).toBeTruthy();
  expect(screen.getByText("外部出处提炼")).toBeTruthy();
  expect(screen.getByText("Agent 推导")).toBeTruthy();
  expect(screen.getByText(/根据错误类型推导/)).toBeTruthy();
  const link = screen.getByRole("link", { name: "dtype" });
  await userEvent.click(link);
  expect(link.getAttribute("href")).toBe("#source-pandas-read-csv");
  expect(
    document.getElementById("source-pandas-read-csv")?.className,
  ).toContain("border-indigo-400");
  expect(
    screen
      .getAllByRole("checkbox")
      .every((box) => !(box as HTMLInputElement).checked),
  ).toBe(true);
});
it("refreshes a 409 and clears the old selection without confirming the new version automatically", async () => {
  server.use(
    http.post("*/api/tasks/review-18/plan/confirm", async ({ request }) => {
      sent.push((await request.json()) as Schema["PlanConfirmationRequest"]);
      plan = {
        ...plan!,
        reference: {
          ...plan!.reference,
          version: 2,
          content_hash: "d".repeat(64),
        },
      };
      task.revision = 5;
      return HttpResponse.json(
        { detail: { message: "stale_confirmation" } },
        { status: 409 },
      );
    }),
  );
  mount();
  await userEvent.click((await screen.findAllByRole("checkbox"))[0]);
  await userEvent.click(button());
  await screen.findByText(
    "方案或任务状态已变化，已重新读取。请重新审阅并勾选方案。",
  );
  await screen.findByText("v2 · 草稿");
  expect((button() as HTMLButtonElement).disabled).toBe(true);
  expect(screen.getByText("已选择 0 项方案")).toBeTruthy();
  expect(sent).toHaveLength(1);
});
it("resets selection if the draft changes while it is being reviewed", async () => {
  const client = mount();
  await userEvent.click((await screen.findAllByRole("checkbox"))[0]);
  plan = {
    ...plan!,
    reference: { ...plan!.reference, content_hash: "d".repeat(64) },
  };
  await client.invalidateQueries({ queryKey: ["plan", task.id] });
  await waitFor(() =>
    expect((button() as HTMLButtonElement).disabled).toBe(true),
  );
  expect(screen.getByText("已选择 0 项方案")).toBeTruthy();
});
it("shows Not found for an empty result and prevents package confirmation", async () => {
  plan!.candidates = [];
  plan!.source_evidence = [];
  mount();
  await screen.findByText("未找到可用方案（Not found）");
  expect(screen.queryByRole("checkbox")).toBeNull();
  expect((button() as HTMLButtonElement).disabled).toBe(true);
  expect(sent).toHaveLength(0);
});
it("distinguishes research in progress from a missing result and surfaces API failures", async () => {
  plan = null;
  task.status = "RESEARCHING";
  task.waiting_reason = null;
  mount();
  await screen.findByText("研究进行中，等待可审阅方案");
  task.status = "FAILED";
  await userEvent.click(screen.getByRole("button", { name: "刷新研究结果" }));
  await screen.findByText("暂无可审阅方案（Not found）");
  server.use(
    http.get("*/api/tasks/review-18/plan", () =>
      HttpResponse.json(
        { detail: { message: "无法读取研究结果" } },
        { status: 500 },
      ),
    ),
  );
  await userEvent.click(screen.getByRole("button", { name: "刷新研究结果" }));
  await screen.findByText("无法读取研究结果");
  expect(screen.queryByText("暂无可审阅方案（Not found）")).toBeNull();
});
it("prevents confirmation when mode belongs to a different goal version", async () => {
  goal.version = 2;
  mount();
  const boxes = await screen.findAllByRole("checkbox");
  expect(screen.getByText(/目标版本已变化/)).toBeTruthy();
  expect(
    (boxes[0] as HTMLInputElement).disabled ||
      boxes[0].closest("fieldset")?.disabled,
  ).toBe(true);
  expect((button() as HTMLButtonElement).disabled).toBe(true);
});
