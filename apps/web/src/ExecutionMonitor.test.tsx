// @vitest-environment jsdom
import { createHash, webcrypto } from "node:crypto";
import {
  afterAll,
  afterEach,
  beforeAll,
  beforeEach,
  expect,
  it,
  vi,
} from "vitest";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter } from "react-router-dom";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { ExecutionMonitor } from "./ExecutionMonitor";
import { sampleReport } from "./mocks/pandas";
import type { Schema, TaskEvent } from "./api/contracts";

let task: Schema["TaskDetail"];
let progress: Schema["RunProgress"];
let reportText: string;
let patchText: string;
let refs: Record<string, Schema["ArtifactRef"]>;
let requests: string[];
const time = "2026-12-12T04:00:00Z";
const log = (seq: number, text: string, runId = "run-19"): TaskEvent => ({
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
const server = setupServer(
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
            items: [
              log(1, "old run message", "old-run"),
              log(2, "current line"),
              stage,
            ],
            next_cursor: "cursor3",
          },
    );
  }),
  http.get("*/api/tasks/task-19/runs/run-19/report", () =>
    HttpResponse.json({
      ...sampleReport("run-19"),
      report: refs.report,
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
    fetch(
      typeof input === "string"
        ? new URL(input, "http://localhost").href
        : input,
      init,
    ),
  );
  vi.stubGlobal("EventSource", Stream);
  vi.stubGlobal("crypto", webcrypto);
});
beforeEach(() => {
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
  vi.unstubAllGlobals();
});
function mount() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <ExecutionMonitor taskId="task-19" />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}
async function connected() {
  await waitFor(() => expect(Stream.instances).toHaveLength(1));
  act(() => Stream.instances[0].onopen?.());
  await screen.findByText("事件流：已连接");
  return Stream.instances[0];
}
it("starts SSE automatically from the initial history cursor and merges overlap in sequence order", async () => {
  const view = mount();
  const stream = await connected();
  expect(stream.url).toBe("/api/tasks/task-19/events/stream?after_seq=3");
  expect(requests).toContain("/api/tasks/task-19/events?limit=50");
  expect(screen.queryByText("old run message")).toBeNull();
  act(() => {
    stream.emit(log(4, "fourth line"));
    stream.emit(log(6, "sixth line"));
    stream.emit(log(4, "fourth line"));
  });
  await userEvent.click(screen.getByRole("button", { name: "加载下一页历史" }));
  await screen.findByText("fifth line");
  expect(screen.getAllByText("fourth line")).toHaveLength(1);
  const text = screen
    .getByText("current line")
    .closest(".min-w-max")?.textContent;
  expect(text).toMatch(/current line.*fourth line.*fifth line.*sixth line/s);
  expect(Stream.instances).toHaveLength(1);
  view.unmount();
  expect(stream.close).toHaveBeenCalled();
});
it("keeps native reconnect behavior and reopens manually after the last accepted event", async () => {
  mount();
  const stream = await connected();
  act(() => {
    stream.emit(log(4, "fourth line"));
    stream.readyState = 0;
    stream.onerror?.();
  });
  await screen.findByText("事件流：连接中断，等待自动重连");
  expect(stream.close).not.toHaveBeenCalled();
  act(() => stream.onmessage?.({ data: "{" }));
  await screen.findByText("收到无法解析的事件，日志流已停止。请重连继续读取。");
  expect(stream.close).toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "重新连接日志流" }));
  await waitFor(() => expect(Stream.instances).toHaveLength(2));
  expect(Stream.instances[1].url).toBe(
    "/api/tasks/task-19/events/stream?after_seq=4",
  );
});
it("updates progress from stage events and closes on terminal status without inventing metrics", async () => {
  mount();
  const stream = await connected();
  progress = { ...progress, stage: "baseline_reproduction", status: "FAILED" };
  task = { ...task, status: "FAILED", revision: 5 };
  act(() =>
    stream.emit({
      ...stage,
      event_id: "e4",
      seq: 4,
      payload: { stage: "baseline_reproduction", status: "FAILED" },
    }),
  );
  await screen.findByText("运行结束 · 正在补齐日志");
  expect(stream.close).not.toHaveBeenCalled();
  act(() => {
    stream.emit(log(5, "final log after state response"));
    stream.emit({
      event_id: "e6",
      task_id: "task-19",
      run_id: "run-19",
      seq: 6,
      timestamp: time,
      type: "task.status_changed",
      payload: { status: "FAILED", revision: 5 },
    });
  });
  await screen.findByText("final log after state response");
  await screen.findByText("运行已结束 · 历史日志");
  await waitFor(() => expect(stream.close).toHaveBeenCalled());
  expect(screen.getAllByText("待接入")).toHaveLength(6);
  expect(screen.queryByRole("progressbar")).toBeNull();
  expect(
    screen
      .getByRole("button", { name: "暂停 / 恢复（M2）" })
      .hasAttribute("disabled"),
  ).toBe(true);
  expect(
    screen.getByRole("button", { name: "取消（M2）" }).hasAttribute("disabled"),
  ).toBe(true);
  expect(screen.queryByText("完成演示实验")).toBeNull();
});
it("discovers patch refs from report.ready and renders verified multi-file artifact bytes", async () => {
  mount();
  const stream = await connected();
  act(() =>
    stream.emit({
      event_id: "e4",
      task_id: "task-19",
      run_id: "run-19",
      seq: 4,
      timestamp: time,
      type: "report.ready",
      payload: { report: refs.report },
    }),
  );
  await screen.findByText("2 个文件");
  expect(requests).toContain("artifact:report");
  expect(requests).toContain("artifact:patch");
  expect(
    screen.getByRole("link", { name: "下载原始补丁" }).getAttribute("href"),
  ).toBe("/api/tasks/task-19/artifacts/patch");
  expect(screen.getByText("+2")).toBeTruthy();
  expect(screen.getByText("-2")).toBeTruthy();
});
it("restores a finished run without SSE and shows empty diff when no patch was produced", async () => {
  task.status = "COMPLETED";
  progress.status = "FINISHED";
  publish(null);
  mount();
  await screen.findByText("本次运行未产出补丁");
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
  await screen.findByText("方案 candidate-2 · 执行 attempt-2");
  await waitFor(() => expect(requests).toContain("artifact:patch2"));
  expect(
    screen.getByRole("link", { name: "下载原始补丁" }).getAttribute("href"),
  ).toBe("/api/tasks/task-19/artifacts/patch2");
});

it("can start replay from zero when the history endpoint fails", async () => {
  server.use(
    http.get("*/api/tasks/task-19/events", () =>
      HttpResponse.json(
        { detail: { message: "历史读取暂时失败" } },
        { status: 500 },
      ),
    ),
  );
  mount();
  const stream = await connected();
  expect(stream.url).toBe("/api/tasks/task-19/events/stream?after_seq=0");
  await screen.findByText("历史读取暂时失败");
  act(() => stream.emit(log(2, "replayed current line")));
  await screen.findByText("replayed current line");
});
