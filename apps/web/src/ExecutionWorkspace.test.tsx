// @vitest-environment jsdom
import { createHash, webcrypto } from "node:crypto";
import { afterAll, afterEach, beforeAll, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { App } from "./App";
import { useWorkspace } from "./store";
import { sampleReport, sampleVersion } from "./mocks/pandas";
import { buildReport } from "./mocks/report";
import type { Schema, TaskEvent } from "./api/contracts";

let task: Schema["TaskDetail"];
let progress: Schema["RunProgress"];
let reportText: string;
let patchText: string;
let refs: Record<string, Schema["ArtifactRef"]>;
let requests: string[];
const time = "2026-12-12T04:00:00Z";
const log = (seq: number, text: string, runId = "run-19"): Schema["LogEvent"] => ({
  event_id: `e${seq}`,
  task_id: "task-19",
  run_id: runId,
  seq,
  timestamp: time,
  type: "log",
  payload: { message: text, channel: "stdout" },
});
const stage: TaskEvent = {
  event_id: "e3",
  task_id: "task-19",
  run_id: "run-19",
  seq: 3,
  timestamp: time,
  type: "execution.stage_changed",
  payload: { stage: "environment_setup", status: "RUNNING" },
};
function ref(id: string, text: string): Schema["ArtifactRef"] {
  return {
    artifact_id: id,
    size_bytes: new TextEncoder().encode(text).byteLength,
    sha256: createHash("sha256").update(text).digest("hex"),
  };
}
function publish(patch: Schema["ArtifactRef"] | null = refs.patch) {
  reportText = JSON.stringify({
    schema_version: 1,
    task_id: "task-19",
    run_id: "run-19",
    attempts: [{ attempt_id: "attempt-1", candidate_id: "candidate-1", patch }],
  });
  refs.report = ref("report", reportText);
}
class Stream {
  static CLOSED = 2;
  static instances: Stream[] = [];
  readyState = 1;
  onopen: (() => void) | null = null;
  onerror: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  close = vi.fn();
  constructor(public url: string) {
    Stream.instances.push(this);
  }
  emit(event: TaskEvent) {
    this.onmessage?.({ data: JSON.stringify(event) });
  }
}
let width = 1200;
const server = setupServer(
  http.get("*/api/tasks", () => HttpResponse.json([task])),
  http.get("*/api/health", () => HttpResponse.json({ status: "ok" })),
  http.get("*/api/tasks/task-19/approvals", () => HttpResponse.json([])),
  http.get("*/api/tasks/task-19/runs", () => HttpResponse.json([])),
  http.get("*/api/tasks/task-19", () => HttpResponse.json(task)),
  http.get("*/api/tasks/task-19/progress", () => HttpResponse.json(progress)),
  http.get("*/api/tasks/task-19/events", ({ request }) => {
    const url = new URL(request.url);
    requests.push(url.pathname + url.search);
    return HttpResponse.json(
      url.searchParams.get("cursor")
        ? {
            items: [log(4, "fourth line"), log(5, "fifth line")],
            next_cursor: null,
          }
        : {
            items: [log(1, "old run message", "old-run"), log(2, "current line"), stage],
            next_cursor: "cursor3",
          },
    );
  }),
  http.get("*/api/tasks/task-19/runs/run-19/report", () =>
    HttpResponse.json({
      ...sampleReport("run-19", refs.report),
      artifacts: [refs.patch],
    }),
  ),
  http.get("*/api/tasks/task-19/artifacts/:id", ({ params }) => {
    requests.push(`artifact:${params.id}`);
    return new HttpResponse(params.id === "report" ? reportText : patchText, {
      headers: { "Content-Type": "application/octet-stream" },
    });
  }),
);
beforeAll(() => {
  server.listen({ onUnhandledFrame: "error" });
  const fetch = globalThis.fetch;
  vi.stubGlobal("fetch", (input: RequestInfo | URL, init?: RequestInit) =>
    fetch(typeof input === "string" ? new URL(input, "http://localhost").href : input, init),
  );
  vi.stubGlobal("EventSource", Stream);
  vi.stubGlobal(
    "ResizeObserver",
    class {
      constructor(private notify: ResizeObserverCallback) {}
      observe(element: Element) {
        if (element.hasAttribute("data-index")) return;
        this.notify(
          [{ contentRect: { width } } as ResizeObserverEntry],
          this as unknown as ResizeObserver,
        );
      }
      unobserve() {}
      disconnect() {}
    },
  );
  // jsdom does not lay out the scroll viewport or measure virtual rows.
  vi.spyOn(Element.prototype, "clientHeight", "get").mockReturnValue(2880);
  vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(24);
  vi.stubGlobal("crypto", webcrypto);
});
beforeEach(() => {
  width = 1200;
  useWorkspace.setState({ runPanelOpen: true, sidebarOpen: true });
  task = {
    id: "task-19",
    title: "执行实验",
    status: "EXECUTING",
    revision: 4,
    latest_run_id: "run-19",
    created_at: time,
    updated_at: time,
  };
  progress = {
    run_id: "run-19",
    status: "RUNNING",
    stage: "environment_setup",
  };
  patchText =
    "diff --git a/one.py b/one.py\n--- a/one.py\n+++ b/one.py\n@@ -1 +1 @@\n-old\n+new\ndiff --git a/two.py b/two.py\n--- a/two.py\n+++ b/two.py\n@@ -1 +1 @@\n-before\n+after\n";
  refs = { patch: ref("patch", patchText) };
  publish();
  requests = [];
  Stream.instances = [];
});
afterEach(() => {
  cleanup();
  server.resetHandlers();
});
afterAll(() => {
  server.close();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});
function mount(page = "execution") {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/tasks/task-19/" + page]}>
        <App />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}
async function connected() {
  await waitFor(() => expect(Stream.instances).toHaveLength(1));
  act(() => Stream.instances[0].onopen?.());
  expect(screen.queryByText("事件流：已连接")).toBeNull();
  return Stream.instances[0];
}
it("starts SSE automatically from the initial history cursor and merges overlap in sequence order", async () => {
  const view = mount();
  const stream = await connected();
  expect(stream.url).toBe("/api/tasks/task-19/events/stream?after_seq=3&clarifications=true");
  expect(requests).toContain("/api/tasks/task-19/events?limit=50");
  expect(screen.queryByText("old run message")).toBeNull();
  act(() => {
    stream.emit(log(4, "fourth line"));
    stream.emit(log(6, "sixth line"));
    stream.emit(log(4, "fourth line"));
  });
  await screen.findByText("sixth line");
  await screen.findByText("fifth line");
  expect(screen.getAllByText("fourth line")).toHaveLength(1);
  const text = screen.getByText("current line").closest('[aria-label="终端日志"]')?.textContent;
  const numbers = [...screen.getByLabelText("终端日志").querySelectorAll("[data-index]")].map(row => row.firstElementChild?.textContent);
  expect(numbers).toEqual(["1", "2", "3", "4"]);
  expect(text).toMatch(/current line.*fourth line.*fifth line.*sixth line/s);
  expect(Stream.instances).toHaveLength(1);
  view.unmount();
  expect(stream.close).toHaveBeenCalled();
});
it("shows the repair stage and readable tool audits without modifying program output", async () => {
  const user = userEvent.setup();
  progress.stage = "solution_execution";
  mount();
  const stream = await connected();
  await screen.findByText("fifth line");
  expect(screen.getByLabelText("执行阶段").querySelector('[aria-current="step"]')?.textContent)
    .toContain("执行修复方案");
  expect(screen.getByText("当前阶段").nextElementSibling?.textContent).toBe("执行修复方案");
  const audit = (seq: number, message: string): TaskEvent => ({
    ...log(seq, message), type: "log", payload: { channel: "system", message },
  });
  act(() => {
    stream.emit(audit(6, "正在修改 Python 源文件 main.py。"));
    stream.emit(audit(7, "execution edit_file completed"));
    stream.emit(audit(8, "execution write_file denied"));
    stream.emit(audit(9, "execution exec_cmd completed"));
    stream.emit(audit(10, "execution apply_patch failed"));
    stream.emit(log(11, "execution edit_file completed"));
    stream.emit(audit(12, "Sandbox 123456789abcdef0123456789abcdef0 owner_release: destroyed"));
  });
  await screen.findByText("正在修改 Python 源文件 main.py。");
  expect(screen.getByText("修改文件 · 已完成").title).toBe("execution edit_file completed");
  expect(screen.getByText("写入文件 · 已拒绝")).toBeTruthy();
  expect(screen.getByText("运行命令 · 已结束")).toBeTruthy();
  expect(screen.getByText("应用补丁 · 调用失败")).toBeTruthy();
  expect(screen.getByText("execution edit_file completed")).toBeTruthy();
  expect(screen.getByText("已释放沙箱 · 12345678").title).toContain("owner_release");
  await user.type(screen.getByLabelText("筛选日志"), "修改文件");
  await user.click(screen.getByRole("button", { name: "复制" }));
  expect(await navigator.clipboard.readText()).toBe("[1] " + time + " 修改文件 · 已完成");
});
it("renders a live candidate, separates exit codes from tool status and retains raw filters", async () => {
  const user = userEvent.setup();
  mount();
  const stream = await connected();
  const activity = (seq: number, message: string, props: Partial<Schema["ExecutionActivity"]>): Schema["LogEvent"] => ({
    ...log(seq, message), payload: { channel: "system", message, activity: {
      group_id: "attempt-1", step_id: "id" + seq, attempt_id: "attempt-1", candidate_id: "candidate-1",
      kind: "stage", status: "started", stage: "solution_execution", ...props,
    } },
  });
  act(() => {
    stream.emit(activity(6, "执行修复", { candidate_index: 1, candidate_count: 2, candidate_title: "修改读取方式" }));
    stream.emit(activity(7, "正在运行测试。", { kind: "exec_cmd" }));
    stream.emit(activity(8, "execution exec_cmd completed", {
      kind: "exec_cmd", step_id: "id7", status: "warning", exit_code: 1, elapsed_ms: 120,
    }));
    stream.emit(activity(9, "正在修改文件。", { kind: "edit_file" }));
  });
  await screen.findByText("方案 1 · 修改读取方式");
  expect(screen.getByText("退出码 1")).toBeTruthy();
  expect(screen.queryByRole("button", { name: "查看记录" })).toBeNull();
  expect(screen.queryByRole("button", { name: "查看输出" })).toBeNull();
  expect(screen.queryByText("查看改动")).toBeNull();
  await user.click(screen.getByRole("button", { name: "原始日志" }));
  await user.type(screen.getByLabelText("筛选日志"), "exec_cmd");
  expect(screen.getByText("execution exec_cmd completed")).toBeTruthy();
  await user.click(screen.getByRole("button", { name: "执行进度" }));
  await user.click(screen.getByRole("button", { name: "操作说明" }));
  expect(screen.getByText(/每个方案的自测/)).toBeTruthy();
  await user.click(screen.getByRole("button", { name: "原始日志" }));
  expect(screen.getByDisplayValue("exec_cmd")).toBeTruthy();
});

it("only previews matching evidence on request, without command headers or variable values", async () => {
  const user = userEvent.setup();
  task.status = "COMPLETED";
  task.package_version = sampleVersion(task.id, "package");
  progress.status = "FINISHED";
  const { files, response, attempts } = await buildReport(task.id, progress.run_id);
  const { attempt_id, candidate_id } = attempts[0];
  const command = '{"argv":["hidden-arg"]}\n--- stdout ---\n2 tests passed\n--- stderr ---\n';
  const doc = JSON.parse(files.get("report.json")!);
  doc.attempts[0].artifacts = [ref("command", command)];
  doc.environment_changes = { [attempt_id]: ["环境变量 LANG  private-before → private-after"] };
  files.set("command", command);
  files.set("report.json", JSON.stringify(doc));
  response.report = ref("report.json", files.get("report.json")!);
  const record = (seq: number, data: Partial<Schema["ExecutionActivity"]>): Schema["LogEvent"] => ({
    ...log(seq, "运行测试"), payload: { channel: "system", message: "运行测试", activity: {
      attempt_id, candidate_id, group_id: attempt_id, step_id: "step" + seq, stage: "solution_execution",
      kind: "exec_cmd", status: "completed", ...data,
    } },
  });
  const items = [
    record(1, { kind: "stage", candidate_index: 1, candidate_count: 2, status: "started" }),
    record(2, { log_artifact_id: "command", elapsed_ms: 1245 }),
    record(3, { log_artifact_id: attempts[1].artifacts[0].artifact_id }),
    record(4, { kind: "attempt_result", verdict: "VERIFIED_CONDITIONAL" }),
  ];
  server.use(
    http.get("*/api/tasks/task-19/events", () => HttpResponse.json({ items, next_cursor: null })),
    http.get("*/api/tasks/task-19/runs/run-19/report", () => HttpResponse.json(response)),
    http.get("*/api/tasks/task-19/research/versions", () => HttpResponse.json({ packages: [] })),
    http.get("*/api/tasks/task-19/artifacts/:id", ({ params }) => {
      requests.push(String(params.id));
      return new HttpResponse(files.get(String(params.id)), { headers: { "Content-Type": "application/octet-stream" } });
    }),
  );
  mount();
  const output = await screen.findByRole("button", { name: "查看输出" });
  expect(requests).toEqual(["report.json"]);
  expect(screen.getAllByText("环境变量 LANG").length).toBeGreaterThan(0);
  expect(document.body.textContent).not.toContain("private-after");
  expect(screen.getByText(/查看验证结果 · 2\/2 通过/)).toBeTruthy();
  await user.click(output);
  await screen.findByText("2 tests passed");
  expect(screen.getByText(/命令耗时 1.25 秒/)).toBeTruthy();
  expect(document.body.textContent).not.toContain("hidden-arg");
  await user.click(screen.getByRole("button", { name: "查看改动" }));
  await screen.findByText("reproduce.py");
  expect(requests).toEqual(["report.json", "command", "read-int64.patch"]);
});

it("keeps native reconnect behavior and reopens manually after the last accepted event", async () => {
  mount();
  const stream = await connected();
  act(() => {
    stream.emit(log(4, "fourth line"));
    stream.readyState = 0;
    stream.onerror?.();
  });
  await screen.findByText("连接已中断，正在重新连接");
  expect(stream.close).not.toHaveBeenCalled();
  act(() => stream.onmessage?.({ data: "{" }));
  await screen.findByText("收到无法解析的事件，日志流已停止。请重连继续读取。");
  expect(stream.close).toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "重新连接" }));
  await waitFor(() => expect(Stream.instances).toHaveLength(2));
  expect(Stream.instances[1].url).toBe("/api/tasks/task-19/events/stream?after_seq=4&clarifications=true");
});
it("updates progress from stage events and closes on terminal status without inventing metrics", async () => {
  mount();
  const stream = await connected();
  expect(screen.queryByRole("button", { name: "管理当前任务" })).toBeNull();
  progress = { ...progress, stage: "baseline_reproduction", status: "FAILED" };
  task = { ...task, status: "FAILED", revision: 5 };
  act(() =>
    stream.emit({
      ...stage,
      event_id: "e6",
      seq: 6,
      payload: { stage: "baseline_reproduction", status: "FAILED" } satisfies Schema["ExecutionStagePayload"],
    }),
  );
  await screen.findByText("正在补齐日志");
  expect(stream.close).not.toHaveBeenCalled();
  act(() => {
    stream.emit(log(7, "final log after state response"));
    stream.emit({
      event_id: "e8",
      task_id: "task-19",
      run_id: "run-19",
      seq: 8,
      timestamp: time,
      type: "task.status_changed",
      payload: { status: "FAILED", revision: 5 },
    });
  });
  await screen.findByText("final log after state response");
  await waitFor(() => expect(stream.close).toHaveBeenCalled());
  expect(screen.queryByText(/Worker 心跳|资源与租约|运行编号|运行已结束 · 历史日志/)).toBeNull();
  expect(screen.getByText("最近更新")).toBeTruthy();
  expect(screen.queryByRole("progressbar")).toBeNull();
  expect(screen.queryByText("完成演示实验")).toBeNull();
});
it("discovers patch refs from report.ready and renders verified multi-file artifact bytes", async () => {
  mount();
  const stream = await connected();
  act(() =>
    stream.emit({
      event_id: "e6",
      task_id: "task-19",
      run_id: "run-19",
      seq: 6,
      timestamp: time,
      type: "report.ready",
      payload: { report: refs.report },
    }),
  );
  await screen.findByText("2 个文件");
  expect(requests).toContain("artifact:report");
  expect(requests).toContain("artifact:patch");
  expect(screen.getByRole("link", { name: "下载原始补丁" }).getAttribute("href")).toBe(
    "/api/tasks/task-19/artifacts/patch",
  );
  expect(screen.getByText("+2")).toBeTruthy();
  expect(screen.getByText("-2")).toBeTruthy();
});
it("restores a finished run without SSE and shows empty diff when no patch was produced", async () => {
  task.status = "COMPLETED";
  progress.status = "FINISHED";
  publish(null);
  mount();
  await screen.findByText("本次运行未产出补丁");
  expect(screen.queryByRole("region", { name: "文件变更" })).toBeNull();
  expect(screen.getByRole("link", { name: "下载原始报告" })).toBeTruthy();
  expect(Stream.instances).toHaveLength(0);
  expect(requests).not.toContain("artifact:patch");
  expect(screen.queryByText(/reproduce.py/)).toBeNull();
});
it("reports artifact integrity failures and retains the download link", async () => {
  task.status = "COMPLETED";
  patchText = patchText.replace("+new", "+bad");
  mount();
  await screen.findByText("工件内容与 SHA-256 引用不符。");
  expect(screen.getByRole("link", { name: "下载原始补丁" })).toBeTruthy();
  expect(screen.queryByText("2 个文件")).toBeNull();
});
it("avoids fetching a patch larger than the preview limit", async () => {
  task.status = "COMPLETED";
  publish({ ...refs.patch, size_bytes: 2 * 1024 * 1024 + 1 });
  mount();
  await screen.findByText("工件超过 2 MiB 预览上限，请下载查看。");
  expect(requests).not.toContain("artifact:patch");
});

it("switches between multiple attempt patches without keeping the previous artifact", async () => {
  task.status = "COMPLETED";
  const document = JSON.parse(reportText);
  document.attempts.push({
    attempt_id: "attempt-2",
    candidate_id: "candidate-2",
    patch: { ...refs.patch, artifact_id: "patch2" },
  });
  reportText = JSON.stringify(document);
  refs.report = ref("report", reportText);
  mount();
  await screen.findByText("2 个文件");
  await userEvent.selectOptions(
    screen.getByRole("combobox", { name: "选择方案执行的补丁" }),
    "attempt-2",
  );
  await screen.findByText("方案 2 · 第 1 次尝试", { selector: "span" });
  expect(screen.queryByText(/candidate-2|attempt-2|SHA-256 校验通过/)).toBeNull();
  await waitFor(() => expect(requests).toContain("artifact:patch2"));
  expect(screen.getByRole("link", { name: "下载原始补丁" }).getAttribute("href")).toBe(
    "/api/tasks/task-19/artifacts/patch2",
  );
});

it("can start replay from zero when the history endpoint fails", async () => {
  server.use(
    http.get("*/api/tasks/task-19/events", () =>
      HttpResponse.json({ detail: { message: "历史读取暂时失败" } }, { status: 500 }),
    ),
  );
  mount();
  const stream = await connected();
  expect(stream.url).toBe("/api/tasks/task-19/events/stream?after_seq=0&clarifications=true");
  await screen.findByText("历史读取暂时失败");
  act(() => stream.emit(log(2, "replayed current line")));
  await screen.findByText("replayed current line");
});

it("drains task pages even if the first 50 events all predate this run", async () => {
  task.status = "COMPLETED";
  progress.status = "FINISHED";
  server.use(
    http.get("*/api/tasks/task-19/events", ({ request }) => {
      const older = Array.from({ length: 50 }, (_, index) => ({
        ...log(index + 1, "research event"),
        run_id: null,
        type: "message.added",
        payload: { message_id: "msg-" + index },
      }));
      return HttpResponse.json(
        new URL(request.url).searchParams.get("cursor") === "after-research"
          ? { items: [log(51, "only actual run log")], next_cursor: null }
          : { items: older, next_cursor: "after-research" },
      );
    }),
  );
  mount();
  await screen.findByText("only actual run log");
  expect(screen.queryByText("research event")).toBeNull();
  expect(Stream.instances).toHaveLength(0);
});

it("preserves logs without promising a report for a failed run returning 404", async () => {
  task.status = "FAILED";
  progress.status = "FAILED";
  server.use(
    http.get(
      "*/api/tasks/task-19/runs/run-19/report",
      () => new HttpResponse(null, { status: 404 }),
    ),
  );
  mount();
  await screen.findByText(/本次运行尚无已发布报告/);
  await screen.findByText("fifth line");
  expect(screen.queryByRole("link", { name: /查看.*报告|下载原始报告/ })).toBeNull();
  expect(Stream.instances).toHaveLength(0);
});

it("directs an unconfirmed task back to research without fetching a run", async () => {
  task = {
    ...task,
    status: "WAITING_USER",
    waiting_reason: "confirm_package",
    latest_run_id: null,
  };
  mount();
  await screen.findByText("等待确认实验资料包");
  expect(screen.getByRole("link", { name: "返回研究页" }).getAttribute("href")).toBe(
    "/tasks/task-19/research",
  );
  expect(screen.queryByLabelText("终端日志")).toBeNull();
  expect(requests).toEqual([]);
  expect(Stream.instances).toHaveLength(0);
});

it("keeps task and run in the waiting state when cancellation precedes sandbox cleanup", async () => {
  task = { ...task, status: "CANCELLING", controls: { allowed_actions: [], pending_action: "cancel" } };
  progress.status = "CANCELLED";
  mount();
  await screen.findByText("已撤销排队，等待停止");
  expect(screen.queryByText("已取消")).toBeNull();
  expect(screen.getByRole("button", { name: "管理当前任务" })).toBeTruthy();
});

it("opens the published report from history and links back to the execution logs", async () => {
  task.status = "COMPLETED";
  progress.status = "FINISHED";
  mount("report");
  const back = await screen.findByRole("link", { name: "返回执行记录" });
  expect(back.getAttribute("href")).toBe("/tasks/task-19/execution");
  await waitFor(() =>
    expect(document.querySelector("aside a[title]")?.getAttribute("href")).toBe(
      "/tasks/task-19/report",
    ),
  );
  await userEvent.click(back);
  await screen.findByText("fifth line");
  expect((await screen.findByRole("link", { name: "查看报告" })).getAttribute("href")).toBe(
    "/tasks/task-19/report",
  );
  expect(Stream.instances).toHaveLength(0);
});

it("restarts the stream and clears old logs and artifacts when the latest run changes", async () => {
  mount();
  const stream = await connected();
  task = { ...task, status: "COMPLETED", revision: 5 };
  progress.status = "FINISHED";
  act(() =>
    stream.emit({
      ...stage,
      seq: 6,
      event_id: "e6",
      type: "task.status_changed",
      payload: { status: "COMPLETED", revision: 5 },
    }),
  );
  await screen.findByText("2 个文件");
  expect(stream.close).toHaveBeenCalled();
  task = { ...task, status: "EXECUTING", revision: 6, latest_run_id: "run-20" };
  progress = { ...progress, run_id: "run-20", status: "RUNNING" };
  await userEvent.click(screen.getByRole("button", { name: "刷新运行状态" }));
  await waitFor(() => expect(Stream.instances).toHaveLength(2));
  const current = Stream.instances[1];
  act(() => {
    current.onopen?.();
    current.emit({
      ...stage,
      seq: 6,
      event_id: "e6",
      type: "task.status_changed",
      payload: { status: "COMPLETED", revision: 5 },
    });
    current.emit(log(7, "new run only", "run-20"));
  });
  await screen.findByText("new run only");
  expect(current.close).not.toHaveBeenCalled();
  expect(screen.queryByText("current line")).toBeNull();
  expect(screen.queryByText("2 个文件")).toBeNull();
});

it("keeps a paused log filter, unread count and keyboard focus on narrow screens", async () => {
  width = 390;
  const user = userEvent.setup();
  mount();
  const stream = await connected();
  await screen.findByText("fifth line");
  await user.type(screen.getByLabelText("筛选日志"), "line");
  await user.click(screen.getByTitle("暂停自动滚动"));
  const open = document.getElementById("open-run-details")!;
  await user.click(open);
  await waitFor(() => expect(document.activeElement?.id).toBe("close-run-details"));
  act(() => stream.emit(log(6, "one more line")));
  await user.keyboard("{Escape}");
  await waitFor(() => expect(document.activeElement).toBe(open));
  expect(screen.getByDisplayValue("line")).toBeTruthy();
  await screen.findByText("1 条新日志 · 回到底部");
  expect(screen.queryByText("one more line")).toBeNull();
  await user.click(screen.getByText("1 条新日志 · 回到底部"));
  await screen.findByText("one more line");
});

it("allows switching past an invalid reference, a missing patch and an empty attempt", async () => {
  task.status = "COMPLETED";
  progress.status = "FINISHED";
  const document = JSON.parse(reportText);
  document.attempts.push(
    { attempt_id: "attempt-2", candidate_id: "bad", patch: {} },
    {
      attempt_id: "attempt-3",
      candidate_id: "missing",
      patch: { ...refs.patch, artifact_id: "missing" },
    },
    { attempt_id: "attempt-4", candidate_id: "none", patch: null },
  );
  reportText = JSON.stringify(document);
  refs.report = ref("report", reportText);
  server.use(
    http.get(
      "*/api/tasks/task-19/artifacts/missing",
      () => new HttpResponse(null, { status: 404 }),
    ),
  );
  mount();
  await screen.findByText("2 个文件");
  const select = screen.getByRole("combobox", { name: "选择方案执行的补丁" });
  await userEvent.selectOptions(select, "attempt-2");
  await screen.findByText("本次尝试的补丁引用格式不正确。");
  await userEvent.selectOptions(select, "attempt-3");
  await screen.findByText("请求失败（HTTP 404）");
  await userEvent.selectOptions(select, "attempt-4");
  await screen.findByText("本次尝试未产出补丁");
  await userEvent.selectOptions(select, "attempt-1");
  await screen.findByText("2 个文件");
  expect(screen.getByText("current line")).toBeTruthy();
});

it("paginates the latest 100 rows and copies just the filtered records", async () => {
  const user = userEvent.setup();
  mount();
  const stream = await connected();
  await screen.findByText("fifth line");
  act(() => {
    for (let n = 6; n <= 110; n++) stream.emit(log(n, "output row " + n));
  });
  await screen.findByText("output row 110");
  expect(screen.queryByText("current line")).toBeNull();
  await user.click(screen.getByRole("button", { name: /加载更早的日志/ }));
  await screen.findByText("current line");
  await user.type(screen.getByLabelText("筛选日志"), "row 110");
  await user.click(screen.getByRole("button", { name: "复制" }));
  expect(await navigator.clipboard.readText()).toBe("[1] " + time + " output row 110");
});

it("keeps header-like patch content inside a hunk and resets both line numbers", async () => {
  task.status = "COMPLETED";
  progress.status = "FINISHED";
  patchText =
    "--- a/doc\n+++ b/doc\n@@ -2 +3 @@\n--- old text\n+++ new text\n@@ -9 +11 @@\n-old\n+new\n";
  refs.patch = ref("patch", patchText);
  publish();
  mount();
  await screen.findByText("++ new text");
  expect(screen.getByText("doc")).toBeTruthy();
  expect(screen.getByText("+2")).toBeTruthy();
  expect(screen.getByText("-2")).toBeTruthy();
  expect(screen.getByText("old").closest("tr")?.cells[0].textContent).toBe("9");
  expect(screen.getByText("new").closest("tr")?.cells[1].textContent).toBe("11");
});
it("bounds the mounted rows after expanding over 10,000 logs and searches unmounted rows", async () => {
  const user = userEvent.setup();
  mount();
  const stream = await connected();
  act(() => {
    for (let i = 10; i <= 10_110; i++) stream.emit(log(i, "batch output id=" + i));
  });
  await user.click(await screen.findByRole("button", { name: "展开全部" }));
  await screen.findByText("10104 / 10104 条日志");
  const viewport = screen.getByLabelText("终端日志");
  // The test viewport holds 120 rows, with a small overscan on each side.
  expect(viewport.querySelectorAll("[data-index]").length).toBeLessThan(140);
  expect(viewport.querySelectorAll("[data-index]").length).toBeGreaterThan(0);
  expect(viewport.textContent).not.toContain("id=6791");
  await user.type(screen.getByLabelText("筛选日志"), "id=6791");
  await screen.findByText("batch output id=6791");
  await user.click(screen.getByRole("button", { name: "复制" }));
  expect(await navigator.clipboard.readText()).toBe("[1] " + time + " batch output id=6791");
});
it("recovers a failed history request and a closed stream on network restoration", async () => {
  let offline = true;
  server.use(http.get("*/api/tasks/task-19/events", () =>
    offline
      ? new HttpResponse(null, { status: 503 })
      : HttpResponse.json({ items: [log(17, "earlier"), log(28, "at disconnect"), log(34, "back online")], next_cursor: null }),
  ));
  mount();
  const source = await connected();
  act(() => {
    source.emit(log(28, "at disconnect"));
    source.readyState = Stream.CLOSED;
    source.onerror?.();
  });
  await screen.findByText("连接已关闭");
  offline = false;
  act(() => { window.dispatchEvent(new Event("online")); });
  await waitFor(() => expect(Stream.instances).toHaveLength(2));
  expect(Stream.instances[1].url).toContain("after_seq=28");
  act(() => {
    Stream.instances[1].onopen?.();
    Stream.instances[1].emit(log(34, "back online"));
    Stream.instances[1].emit(log(39, "next live"));
  });
  await screen.findByText("next live");
  const rows = screen.getByLabelText("终端日志").querySelectorAll("[data-index]");
  expect([...rows].map((row) => row.lastElementChild?.textContent)).toEqual([
    "earlier", "at disconnect", "back online", "next live",
  ]);
  expect(screen.queryByText("历史记录加载不完整，点击重试")).toBeNull();
});
