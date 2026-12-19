// @vitest-environment jsdom
import { afterAll, afterEach, beforeAll, expect, it, vi } from "vitest";
import {
  cleanup,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Route, Routes, useParams } from "react-router-dom";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { Dashboard } from "./Dashboard";
import { ManualOrchestratorModal } from "./HomeChat";
import { taskPath } from "./api/task-navigation";
import type { Schema } from "./api/contracts";
import { useWorkspace } from "./store";

const tasks: Schema["TaskSummary"][] = [
  {
    id: "task-17",
    title: "CSV 目标确认",
    status: "WAITING_USER",
    waiting_reason: "confirm_goal",
    updated_at: "2026-12-10T01:00:00Z",
  },
  {
    id: "task-18",
    title: "依赖方案确认",
    status: "WAITING_USER",
    waiting_reason: "confirm_package",
    updated_at: "2026-12-10T01:00:00Z",
  },
  {
    id: "task-19",
    title: "执行中的实验",
    status: "EXECUTING",
    updated_at: "2026-12-10T01:00:00Z",
  },
  {
    id: "task-20",
    title: "已完成的实验",
    status: "COMPLETED",
    updated_at: "2026-12-10T01:00:00Z",
  },
];
const totals: Schema["DashboardSummary"] = {
  waiting_confirmation: 2,
  executing: 1,
  queued: 0,
  sandbox_usage: { used: 1, capacity: 4 },
};
const requests: URL[] = [];
const server = setupServer(
  http.get("*/api/dashboard/summary", () => HttpResponse.json(totals)),
  http.get("*/api/tasks", ({ request }) => {
    const url = new URL(request.url);
    requests.push(url);
    const search = (url.searchParams.get("search") ?? "").toLowerCase(),
      status = url.searchParams.get("status");
    return HttpResponse.json(
      tasks.filter(
        (task) =>
          (!status || task.status === status) &&
          `${task.id} ${task.title}`.toLowerCase().includes(search),
      ),
    );
  }),
);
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
  server.resetHandlers();
  requests.length = 0;
  useWorkspace.setState({ search: "", status: "" });
});
afterAll(() => {
  server.close();
  vi.unstubAllGlobals();
});
function mount() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <Dashboard onOpenManualCreate={() => {}} onStartNewChat={() => {}} />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}
it("loads real-contract totals and routes review and progress actions by task state", async () => {
  mount();
  expect(await screen.findByRole("link", { name: "审阅目标" })).toHaveProperty(
    "pathname",
    "/tasks/task-17/chat",
  );
  expect(screen.queryByRole("columnheader", { name: "编号" })).toBeNull();
  expect(screen.queryByText("task-17")).toBeNull();
  expect(screen.getByRole("link", { name: "审阅方案" })).toHaveProperty(
    "pathname",
    "/tasks/task-18/research",
  );
  expect(screen.getByRole("link", { name: "查看进度" })).toHaveProperty(
    "pathname",
    "/tasks/task-19/execution",
  );
  expect(screen.getByRole("link", { name: "查看报告" })).toHaveProperty(
    "pathname",
    "/tasks/task-20/report",
  );
  const stats = within(screen.getByRole("region", { name: "任务统计" }));
  expect(stats.getByText("2", { exact: true })).toBeTruthy();
  expect(stats.getByText("0", { exact: true })).toBeTruthy();
  expect(stats.getByText("1 / 4", { exact: true })).toBeTruthy();
});
it("sends identifier/name and status filters to the API without filtering global totals", async () => {
  const user = userEvent.setup();
  mount();
  await screen.findByRole("table", { name: "近期任务" });
  await user.type(screen.getByRole("textbox", { name: "搜索任务" }), "task-17");
  await user.selectOptions(
    screen.getByRole("combobox", { name: "筛选任务状态" }),
    "WAITING_USER",
  );
  await waitFor(() =>
    expect(requests.at(-1)?.searchParams.get("status")).toBe("WAITING_USER"),
  );
  expect(requests.at(-1)?.searchParams.get("search")).toBe("task-17");
  expect(await screen.findByText("共 1 项匹配任务")).toBeTruthy();
  expect(
    within(screen.getByRole("region", { name: "任务统计" })).getByText("2", {
      exact: true,
    }),
  ).toBeTruthy();
});
it("keeps the search controls available while the list is loading", async () => {
  let release!: () => void;
  const pending = new Promise<void>((resolve) => {
    release = resolve;
  });
  server.use(
    http.get("*/api/tasks", async () => {
      await pending;
      return HttpResponse.json(tasks);
    }),
  );
  mount();
  expect(screen.getByRole("textbox", { name: "搜索任务" })).toBeTruthy();
  expect(screen.getByRole("status", { name: "正在加载" })).toBeTruthy();
  release();
  expect(await screen.findByRole("link", { name: "审阅目标" })).toBeTruthy();
});
it("distinguishes no matches from an empty workspace and clears both filters", async () => {
  const user = userEvent.setup();
  mount();
  await screen.findByRole("table", { name: "近期任务" });
  await user.type(screen.getByRole("textbox", { name: "搜索任务" }), "missing");
  await user.selectOptions(
    screen.getByRole("combobox", { name: "筛选任务状态" }),
    "FAILED",
  );
  expect(await screen.findByText("没有匹配的任务")).toBeTruthy();
  await user.click(screen.getByRole("button", { name: "清除筛选" }));
  expect(await screen.findByRole("link", { name: "审阅目标" })).toBeTruthy();
  expect(
    (screen.getByRole("textbox", { name: "搜索任务" }) as HTMLInputElement)
      .value,
  ).toBe("");
  expect(
    (
      screen.getByRole("combobox", {
        name: "筛选任务状态",
      }) as HTMLSelectElement
    ).value,
  ).toBe("");
});
it("shows a useful initial empty state instead of asking to clear nonexistent filters", async () => {
  server.use(http.get("*/api/tasks", () => HttpResponse.json([])));
  mount();
  expect(await screen.findByText("还没有任务")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "清除筛选" })).toBeNull();
});
it("retries a list failure without hiding available statistics", async () => {
  let fail = true;
  server.use(
    http.get("*/api/tasks", () =>
      fail ? new HttpResponse(null, { status: 503 }) : HttpResponse.json(tasks),
    ),
  );
  const user = userEvent.setup();
  mount();
  expect(await screen.findByText(/任务读取失败/)).toBeTruthy();
  expect(
    within(screen.getByRole("region", { name: "任务统计" })).getByText("1 / 4"),
  ).toBeTruthy();
  fail = false;
  await user.click(
    within(screen.getByRole("region", { name: "任务列表" })).getByRole(
      "button",
      { name: "重试" },
    ),
  );
  expect(await screen.findByRole("link", { name: "审阅目标" })).toBeTruthy();
});
it("keeps tasks usable when statistics fail and refreshes the failed totals", async () => {
  let fail = true;
  server.use(
    http.get("*/api/dashboard/summary", () =>
      fail
        ? new HttpResponse(null, { status: 503 })
        : HttpResponse.json(totals),
    ),
  );
  const user = userEvent.setup();
  mount();
  expect(await screen.findByText(/统计读取失败/)).toBeTruthy();
  expect(await screen.findByRole("link", { name: "审阅目标" })).toBeTruthy();
  fail = false;
  await user.click(
    within(screen.getByRole("region", { name: "任务统计" })).getByRole(
      "button",
      { name: "重试" },
    ),
  );
  expect(
    await within(screen.getByRole("region", { name: "任务统计" })).findByText(
      "1 / 4",
    ),
  ).toBeTruthy();
});
it("does not replace a newer search result when an older request finishes later", async () => {
  let release!: () => void;
  let oldRequestReturned = false;
  const pending = new Promise<void>((resolve) => {
    release = resolve;
  });
  const seen: string[] = [];
  server.use(
    http.get("*/api/tasks", async ({ request }) => {
      const search = new URL(request.url).searchParams.get("search") ?? "";
      seen.push(search);
      if (search === "slow") {
        await pending;
        oldRequestReturned = true;
        return HttpResponse.json([{ ...tasks[0], title: "过时结果" }]);
      }
      return HttpResponse.json(
        search === "fast" ? [{ ...tasks[1], title: "最新结果" }] : tasks,
      );
    }),
  );
  const user = userEvent.setup();
  mount();
  await screen.findByRole("table", { name: "近期任务" });
  const input = screen.getByRole("textbox", { name: "搜索任务" });
  await user.type(input, "slow");
  await waitFor(() => expect(seen).toContain("slow"));
  await user.clear(input);
  await user.type(input, "fast");
  expect(await screen.findByRole("link", { name: "最新结果" })).toBeTruthy();
  release();
  await waitFor(() => expect(oldRequestReturned).toBe(true));
  await waitFor(() =>
    expect(screen.queryByRole("link", { name: "过时结果" })).toBeNull(),
  );
});
it("encodes task identifiers in review URLs", () => {
  expect(taskPath({ ...tasks[0], id: "task / 1" })).toBe(
    "/tasks/task%20%2F%201/chat",
  );
});

it("creates a task through ManualOrchestratorModal in real API mode and navigates to chat", async () => {
  let received: Schema["TaskCreateRequest"] | undefined;
  server.use(
    http.post("*/api/tasks", async ({ request }) => {
      received = (await request.json()) as Schema["TaskCreateRequest"];
      return HttpResponse.json<Schema["TaskDetail"]>(
        {
          id: "real-task-1",
          title: "pandas CSV Int64",
          status: "CREATED",
          revision: 0,
          created_at: "2026-12-10T01:00:00Z",
          updated_at: "2026-12-10T01:00:00Z",
        },
        { status: 201 },
      );
    }),
  );
  function ChatTarget() {
    const { id } = useParams();
    return <p>已跳转到任务：{id}</p>;
  }
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  const onClose = vi.fn();
  const user = userEvent.setup();
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/tasks"]}>
        <Routes>
          <Route
            path="/tasks"
            element={<ManualOrchestratorModal open onClose={onClose} />}
          />
          <Route path="/tasks/:id/chat" element={<ChatTarget />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  const submit = screen.getByRole("button", { name: "提交草稿" });
  expect(submit.hasAttribute("disabled")).toBe(true);
  await user.type(screen.getByRole("textbox", { name: "任务标题" }), "pandas CSV Int64");
  await user.type(screen.getByRole("textbox", { name: "问题现象与预期结果" }), "id 列变成 float64");
  await user.click(submit);
  expect(await screen.findByText("已跳转到任务：real-task-1")).toBeTruthy();
  expect(onClose).toHaveBeenCalledTimes(1);
  expect(received?.prompt).toContain("pandas CSV Int64");
  expect(received?.prompt).toContain("id 列变成 float64");
  expect(received?.prompt).not.toContain("运行环境");
});
