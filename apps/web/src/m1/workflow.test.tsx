// @vitest-environment jsdom
import { afterEach, beforeAll, afterAll, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Outlet, Route, Routes } from "react-router-dom";
import { setupServer } from "msw/node";
import { handlers } from "../mocks/handlers";
import { sampleGoal, samplePlan, sampleReport } from "../mocks/pandas";
import type { Schema } from "../api/contracts";
vi.stubEnv("VITE_API_MODE", "mock");
const { M1Research } = await import("./Research");
const { M1Chat } = await import("./Chat");
const { M1Report } = await import("./Report");
const { api } = await import("../api/client");
const server = setupServer(...handlers);
beforeAll(() => {
  server.listen({ onUnhandledFrame: "error" });
  const intercepted = globalThis.fetch;
  vi.stubGlobal("fetch", (input: RequestInfo | URL, init?: RequestInit) =>
    intercepted(
      typeof input === "string"
        ? new URL(input, "http://localhost").href
        : input,
      init,
    ),
  );
});
afterEach(() => {
  cleanup();
  sessionStorage.clear();
  vi.restoreAllMocks();
});
afterAll(() => {
  server.close();
  vi.unstubAllGlobals();
  vi.unstubAllEnvs();
});
const task: Schema["TaskDetail"] = {
  id: "waiting-0",
  title: "CSV 目标",
  status: "WAITING_USER",
  waiting_reason: "confirm_package",
  revision: 3,
  created_at: "2026-12-08T00:00:00Z",
  updated_at: "2026-12-08T00:00:00Z",
};
function mount(
  element: React.ReactNode,
  current = task,
  cache?: (client: QueryClient) => void,
) {
  const client = new QueryClient({
    defaultOptions: {
      queries: { retry: false, staleTime: Infinity },
      mutations: { retry: false },
    },
  });
  cache?.(client);
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <Routes>
          <Route element={<Outlet context={current} />}>
            <Route index element={element} />
            <Route path="tasks/:id/execution" element={<p>执行页</p>} />
          </Route>
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return client;
}
it("requires explicit candidate selection and submits the reviewed version and all selected ids", async () => {
  const user = userEvent.setup(),
    plan = samplePlan(task.id);
  const confirm = vi
    .spyOn(api, "confirmPlan")
    .mockResolvedValue({
      task: { ...task, status: "EXECUTING", waiting_reason: null },
      confirmation: {
        confirmation_id: "c1",
        target_kind: "package",
        task_id: task.id,
        target: plan.reference,
        channel: "button",
        confirmed_at: task.updated_at,
      },
    });
  mount(<M1Research />, task, (client) => {
    client.setQueryData(["plan", task.id], plan);
    client.setQueryData(["goal", task.id], sampleGoal(task.id));
  });
  const button = screen.getByRole("button", { name: "确认资料包并开始实验" });
  expect(button.hasAttribute("disabled")).toBe(true);
  await user.click(
    screen.getByRole("checkbox", { name: "读取 CSV 时指定 nullable Int64" }),
  );
  await user.click(
    screen.getByRole("checkbox", { name: "使用 Int64Dtype 对象声明列类型" }),
  );
  await user.click(button);
  await waitFor(() =>
    expect(confirm).toHaveBeenCalledWith(task.id, {
      reviewed: plan.reference,
      expected_revision: 3,
      selected_candidate_ids: ["read-int64", "read-int64-dtype"],
    }),
  );
});
it("blocks confirmation when goal edits are unsaved, including explicit text confirmation", async () => {
  const user = userEvent.setup(),
    current = {
      ...task,
      id: "demo-2",
      waiting_reason: "confirm_goal" as const,
    };
  const goal = sampleGoal(current.id);
  const send = vi.spyOn(api, "addMessage");
  mount(<M1Chat />, current, (client) => {
    client.setQueryData(["goal", current.id], goal);
    client.setQueryData(["messages", current.id], []);
  });
  await user.type(screen.getByRole("textbox", { name: "预期行为" }), " 修改");
  expect(
    screen
      .getByRole("button", { name: "确认目标并开始研究" })
      .hasAttribute("disabled"),
  ).toBe(true);
  await user.type(
    screen.getByRole("textbox", { name: "补充问题" }),
    "确认目标 v1",
  );
  await user.click(screen.getByRole("button", { name: /^发送$/ }));
  expect(
    await screen.findByText("请先保存右侧目标修改，再审阅新版本并确认。"),
  ).toBeTruthy();
  expect(send).not.toHaveBeenCalled();
});
it.each([
  ["VERIFIED_CONDITIONAL", "有条件验证通过"],
  ["REPRODUCED_UNRESOLVED", "已复现，未解决"],
  ["NOT_REPRODUCED", "未复现"],
  ["INCONCLUSIVE", "证据不足"],
  ["ENVIRONMENT_UNSUPPORTED", "环境不支持"],
] as const)(
  "renders %s from the report without inventing missing assertion results",
  async (verdict, label) => {
    const current = {
      ...task,
      status: "COMPLETED" as const,
      waiting_reason: null,
      latest_run_id: "report-run",
    };
    const report = sampleReport("report-run");
    report.verification.verdict = verdict;
    if (verdict !== "VERIFIED_CONDITIONAL") report.reproduction_package = null;
    mount(<M1Report />, current, (client) =>
      client.setQueryData(["report", current.id, "report-run"], report),
    );
    expect(screen.getByText(label, { exact: true })).toBeTruthy();
    expect(screen.getByText("未评测", { exact: true })).toBeTruthy();
    expect(
      screen
        .getByRole("button", { name: "下载复现包 .zip" })
        .hasAttribute("disabled"),
    ).toBe(verdict !== "VERIFIED_CONDITIONAL");
  },
);
