// @vitest-environment jsdom
import { afterAll, afterEach, beforeAll, beforeEach, expect, it, vi } from "vitest";
import { act, cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { App } from "./App";
import { taskActionLabel, taskPath, taskStage } from "./api/task-navigation";
import { useWorkspace } from "./store";
import type { Schema } from "./api/contracts";
import { installTestDialog } from "./mocks/dialog-test";
import { sampleGoal, samplePlan } from "./mocks/pandas";

let task: Schema["TaskDetail"];
let plan: Schema["PlanDraft"] | null;
let goal: Schema["GoalCardVersion"];
let sent: Schema["PlanConfirmationRequest"][];
let width: number;
let stream: { onmessage: ((event: MessageEvent) => void) | null; onerror?: () => void; url: string };
const server = setupServer(
  http.get("*/api/tasks/review-18/approvals", () => HttpResponse.json([])),
  http.get("*/api/health", () => HttpResponse.json({ status: "ok" })),
  http.get("*/api/tasks", () => HttpResponse.json([task])),
  http.get("*/api/tasks/review-18/messages", () => HttpResponse.json([])),
  http.get("*/api/tasks/:id/events", () => HttpResponse.json({ items: [], next_cursor: null })),
  http.get("*/api/tasks/review-18/progress", () =>
    HttpResponse.json({ run_id: "run-18", status: "RUNNING", stage: "environment_setup" }),
  ),
  http.get("*/api/tasks/review-18", () => HttpResponse.json(task)),
  http.get("*/api/tasks/review-18/plan", () =>
    plan ? HttpResponse.json(plan) : new HttpResponse(null, { status: 404 }),
  ),
  http.get("*/api/tasks/review-18/goal", () => HttpResponse.json(goal)),
  http.get("*/api/tasks/review-18/research/versions", () => HttpResponse.json({
    revision: task.revision, goals: [goal], packages: [],
    drafts: plan ? [{ draft: plan, confirmable: task.waiting_reason === "confirm_package" }] : [],
  })),
  http.get("*/api/tasks/other/research/versions", () => HttpResponse.json({
    revision: 4, goals: [sampleGoal("other")], packages: [],
    drafts: [{ draft: samplePlan("other"), confirmable: true }],
  })),
  http.post("*/api/tasks/review-18/plan/confirm", async ({ request }) => {
    sent.push((await request.json()) as Schema["PlanConfirmationRequest"]);
    task = {
      ...task,
      status: "EXECUTING",
      waiting_reason: null,
      revision: task.revision + 1,
      latest_run_id: "run-18",
      package_version: { ...plan!.reference, content_hash: "c".repeat(64) },
    };
    return HttpResponse.json({ task });
  }),
);
beforeAll(() => {
  installTestDialog();
  server.listen({ onUnhandledFrame: "error" });
  vi.stubGlobal(
    "EventSource",
    class {
      onmessage = null;
      constructor(public url: string) {
        stream = this;
      }
      close() {}
    },
  );
  vi.stubGlobal(
    "ResizeObserver",
    class {
      constructor(private notify: (entries: { contentRect: { width: number } }[]) => void) {}
      observe() {
        this.notify([{ contentRect: { width } }]);
      }
      unobserve() {}
      disconnect() {}
    },
  );
  vi.stubGlobal("requestAnimationFrame", (callback: FrameRequestCallback) =>
    setTimeout(() => callback(0), 0),
  );
  const fetch = globalThis.fetch;
  vi.stubGlobal("fetch", (input: RequestInfo | URL, init?: RequestInit) =>
    fetch(typeof input === "string" ? new URL(input, "http://localhost").href : input, init),
  );
});
beforeEach(() => {
  width = 960;
  useWorkspace.setState({ planPanelOpen: true });
  Element.prototype.scrollIntoView = vi.fn();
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
  task.goal_version = plan.goal_version;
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
function Location() {
  const navigate = useNavigate();
  return (
    <>
      <output data-testid="path">{useLocation().pathname}</output>
      <button onClick={() => navigate("/tasks/other/research")}>切换任务</button>
    </>
  );
}

function mount(stage = "research") {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/tasks/review-18/" + stage]}>
        <App />
        <Location />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return client;
}

const button = () => screen.getByRole<HTMLButtonElement>("button", { name: "冻结资料包并执行" });
const boxes = () => screen.findAllByRole<HTMLInputElement>("checkbox");
const click = (name: string | RegExp) => userEvent.click(screen.getByRole("button", { name }));

it("keeps network permission visible before confirmation and groups detailed limits", async () => {
  task.research_chat = true;
  plan!.execution_scope.experiment = { identity: "container-root", version: 3, sources: ["pypi", "debian-bookworm"],
    max_bytes: 2 ** 29, max_requests: 24, max_seconds: 120, variables: ["LANG"] };
  mount();
  await userEvent.click(await screen.findByRole("checkbox", { name: /执行 读取 CSV/ }, { timeout: 3000 }));
  await click(/审阅并执行/);
  const details = screen.getByText("查看完整环境与下载限制").closest("details")!;
  expect(details.open).toBe(false);
  expect(screen.getByText(/允许联网安装依赖/).closest("details")).toBeNull();
  expect(screen.getByText(/独立验证与回放均断网/).closest("details")).toBeNull();
  expect(screen.getByText("允许写入 · reproduce.py")).toBeTruthy();
  await userEvent.click(details.querySelector("summary")!);
  expect(details.open).toBe(true);
  expect(details.textContent).toContain("pypi.tuna.tsinghua.edu.cn");
  expect(details.textContent).toContain("Debian 系统包");
  expect(details.textContent).toContain("24 次，512 MiB，120 秒");
  expect(sent).toHaveLength(0);
});

it.each(["WAITING_USER", "COMPLETED", "FAILED"] as const)("keeps failure discussion available in %s", async status => {
  task = {...task, status, research_chat:true, latest_run_id:"run-18", research_status:"analyzed",
    waiting_reason:status === "WAITING_USER" ? "research_followup" : null};
  const questions: Schema["ResearchMessage"][] = [];
  server.use(
    http.get("*/api/tasks/review-18/messages", () => HttpResponse.json([
      {message_id:"why",role:"assistant",text:"复现时重复安装了依赖。",attachments:[]},
    ])),
    http.get("*/api/tasks/review-18/research-outcome", () => HttpResponse.json({
      status:"analyzed",source_execution:{run_id:"run-18"},warnings:["复现时重复安装了依赖。"],questions:[],
    })),
    http.get("*/api/tasks/review-18/research/versions", () => HttpResponse.json({
      revision:task.revision,goals:[goal],can_continue:true,trigger_notice:"无需给验证容器开放网络。",
      packages:[],drafts:[{draft:plan,confirmable:false}],
    })),
    http.post("*/api/tasks/review-18/research/messages", async ({request}) => {
      questions.push(await request.json() as Schema["ResearchMessage"]);
      return HttpResponse.json({status:"RESEARCHING"});
    }),
  );
  mount();
  await screen.findByText("研究对话");
  await screen.findByText("复现时重复安装了依赖。");
  await screen.findByText("无需给验证容器开放网络。");
  expect((await boxes()).every(box=>box.disabled)).toBe(true);
  const input = await screen.findByPlaceholderText(/询问失败原因/);
  await userEvent.type(input, "下一步呢？");
  await click("发送");
  await waitFor(()=>expect(questions).toHaveLength(1));
  expect(questions[0].text).toBe("下一步呢？");
  expect(questions[0].citation?.version).toEqual(plan!.reference);
  expect(sent).toHaveLength(0);
});

it("shows the frozen dependencies and setup grants before the final chat confirmation", async () => {
  task.research_chat = true;
  localStorage.removeItem("repro:selection:" + task.id);
  plan!.execution_scope.setup_network_hosts = ["pypi.org", "files.pythonhosted.org"];
  mount();
  await screen.findByText("研究对话", {}, {timeout:4000});
  await userEvent.click((await boxes())[0]);
  await click(/审阅并执行/);
  expect(screen.getByText(/确认后允许准备阶段访问/).textContent).toContain("pypi.org、files.pythonhosted.org");
  expect(screen.getByText(/依赖 ·/).textContent).toContain("pandas==2.2.3");
  expect(screen.getByText(/允许写入 ·/).textContent).toContain("reproduce.py");
  expect(sent).toHaveLength(0);
  await click("确认并开始执行");
  await waitFor(() => expect(sent).toHaveLength(1));
  expect(sent[0].reviewed).toEqual(plan!.reference);
  localStorage.removeItem("repro:selection:" + task.id);
});

it("keeps viewing, citing and checking independent and drops materially changed checks", async () => {
  task.research_chat = true;
  localStorage.removeItem("repro:selection:" + task.id);
  const client = mount();
  await screen.findByText("研究对话", {}, {timeout:4000});
  const [first, second] = await boxes();
  await userEvent.click(first);
  await userEvent.click(second);
  await click(/读取后转换列类型/);
  expect(screen.getByLabelText("移除方案引用").textContent).toContain("读取后转换列类型");
  await click("移除方案引用");
  expect(first.checked && second.checked).toBe(true);
  const old = plan!;
  plan = {...old, reference:{...old.reference, version:2, content_hash:"a".repeat(64)},
    candidates:[{...old.candidates[0], steps:["换用新的执行命令"]}, {...old.candidates[1],derivation:"补充说明"}]};
  task = {...task, revision:5};
  server.use(http.get("*/api/tasks/review-18/research/versions", () => HttpResponse.json({
    revision:5, goals:[goal], packages:[], drafts:[{draft:plan,confirmable:true},{draft:old,confirmable:false}],
  })));
  act(()=>{client.setQueryData(["task",task.id],task);});
  await screen.findByText("有变更");
  const latest = await boxes();
  expect(latest.map(el=>el.checked)).toEqual([false,true]);
  expect(sent).toEqual([]);
  localStorage.removeItem("repro:selection:" + task.id);
});

it("clears an Oracle-only selection and compares scripts even when the next revision replaces every candidate", async () => {
  task.research_chat = true;
  localStorage.removeItem("repro:selection:" + task.id);
  plan!.verification_oracle.files = [
    {path:"aaa.py",artifact:{artifact_id:"input",sha256:"1".repeat(64),size_bytes:99}},
    {path:"check.py",artifact:{
    artifact_id:"old-script", sha256:"d".repeat(64), size_bytes:17,
  }}];
  const client = mount();
  await screen.findByText("研究对话");
  const [first] = await boxes();
  await userEvent.click(first);
  const before = plan!;
  const file = before.verification_oracle.files[1];
  const oracle = {...before.verification_oracle, files: [before.verification_oracle.files[0], {...file, artifact: {
    ...file.artifact, artifact_id:"new-script", sha256:"e".repeat(64),
  }}]};
  plan = {...before, reference:{...before.reference, version:2, content_hash:"a".repeat(64)}, verification_oracle:oracle};
  server.use(
    http.get("*/api/tasks/review-18/artifacts/:id", ({params}) =>
      HttpResponse.text(params.id === "new-script" ? "assert fixed()" : "assert previous()")),
    http.get("*/api/tasks/review-18/research/versions", () => HttpResponse.json({
      revision:task.revision, goals:[goal], packages:[],
      drafts:[{draft:plan,confirmable:true,base_version:1},{draft:before,confirmable:false}],
    })),
  );
  task = {...task, revision:5};
  act(()=>{client.setQueryData(["task",task.id],task);});
  await userEvent.click(await screen.findByText(/验证脚本内容已变更/));
  expect((await boxes())[0].checked).toBe(false);
  await screen.findByText("assert fixed()");
  expect(screen.getByText("assert previous()")).toBeTruthy();
  plan = {...plan, reference:{...before.reference,version:3,content_hash:"b".repeat(64)},
    candidates:[{...before.candidates[0], candidate_id:"replacement"}],
    environment_spec:{...before.environment_spec,dependencies:["new-parser==2.0"]}};
  task = {...task, revision:6};
  act(()=>{client.setQueryData(["task",task.id],task);});
  await screen.findByText("new-parser==2.0");
  expect(screen.getByText(/已移除候选/)).toBeTruthy();
  expect(sent).toEqual([]);
  localStorage.removeItem("repro:selection:" + task.id);
});

it("opens real research from chat and submits the displayed version once in draft order", async () => {
  mount("chat");
  await userEvent.click(await screen.findByRole("link", { name: "查看研究阶段" }));
  const [first, second] = await boxes();
  expect(first.checked || second.checked).toBe(false);
  expect(button().disabled).toBe(true);
  await userEvent.click(second);
  await userEvent.click(first);
  expect(screen.getByText("已选 2 / 2 项")).toBeTruthy();
  await userEvent.click(button());
  await waitFor(() =>
    expect(screen.getByTestId("path").textContent).toBe("/tasks/review-18/execution"),
  );
  expect(sent).toEqual([
    {
      reviewed: plan!.reference,
      expected_revision: 4,
      selected_candidate_ids: plan!.candidates.map((item) => item.candidate_id),
    },
  ]);
});

it("keeps instructions as prose and renders indexed assignments and fenced snippets as code", async () => {
  const assignment = plan!.candidates[1].steps[0];
  plan!.candidates[1].steps = ["检查缺失值位置。", assignment, "```python\nprint(df.dtypes)\n```"];
  mount();
  await boxes();
  expect(screen.getByText("检查缺失值位置。").closest("pre")).toBeNull();
  expect(screen.getByText(assignment).closest("pre")).toBeTruthy();
  expect(screen.getByText("print(df.dtypes)").closest("pre")).toBeTruthy();
});

it("distinguishes citations and derivation, and preserves selection while following evidence", async () => {
  goal.research_mode = "specified";
  goal.specified_solution = "使用可空整数";
  plan!.candidates[0].derivation = "由预期的列类型推导";
  plan!.source_evidence[0].source_url = "javascript:alert(1)";
  plan!.source_evidence[0].excerpt = "<script>untrusted</script>";
  mount();
  const [first, second] = await boxes();
  expect(screen.getByText("验证指定方案")).toBeTruthy();
  expect(screen.getByText("使用可空整数")).toBeTruthy();
  expect(screen.getAllByText("Agent 推导")).toHaveLength(2);
  await userEvent.click(second);
  await click("dtype");
  expect(screen.getByText("<script>untrusted</script>")).toBeTruthy();
  expect(screen.queryByRole("link", { name: /javascript/ })).toBeNull();
  await click(/全部来源/);
  await userEvent.click(screen.getAllByRole("button", { name: /定位到/ })[1]);
  await waitFor(() => expect(document.activeElement?.id).toBe("candidate-read-int64"));
  expect(first.checked).toBe(false);
  expect(second.checked).toBe(true);
  expect(screen.getByRole("link", { name: /integer_na/ })).toBeTruthy();
  await userEvent.click(screen.getAllByText("推导依据")[0]);
  expect(screen.getByText("由预期的列类型推导")).toBeTruthy();
  await click(/移除读取后/);
  expect(button().disabled).toBe(true);
});

it("locates shared evidence in the wide source column without selecting either solution", async () => {
  width = 1200;
  plan!.candidates[1].evidence_ids = ["pandas-read-csv"];
  mount();
  const checkboxes = await boxes();
  await userEvent.click(screen.getAllByRole("button", { name: "dtype" })[0]);
  const source = document.getElementById("source-pandas-read-csv")!;
  await waitFor(() => expect(document.activeElement).toBe(source));
  expect(source.getAttribute("aria-current")).toBe("true");
  await click(/定位到「读取后/);
  await waitFor(() => expect(document.activeElement?.id).toBe("candidate-convert-int64"));
  expect(checkboxes.every((box) => !box.checked)).toBe(true);
});

it("returns keyboard focus and preserves decisions on compact screens", async () => {
  width = 390;
  mount();
  const [first] = await boxes();
  await userEvent.click(first);
  await click("审阅资料包");
  expect(screen.getByRole("button", { name: "返回方案" })).toBe(document.activeElement);
  expect(button().disabled).toBe(false);
  await userEvent.keyboard("{Escape}");
  await waitFor(() => expect(document.activeElement?.id).toBe("open-plan-panel"));
  expect(first.checked).toBe(true);
});

it.each(["CREATED", "WAITING_USER"] as const)(
  "links back to chat before confirmation in %s",
  async (status) => {
    task = {
      ...task,
      status,
      goal_version: null,
      waiting_reason: status === "CREATED" ? null : "confirm_goal",
    };
    mount();
    expect(
      (await screen.findByRole("link", { name: "返回对话审阅目标" })).getAttribute("href"),
    ).toBe("/tasks/review-18/chat");
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByRole("checkbox")).toBeNull();
  },
);

it("replays research activity without refetching known revisions and batches publication", async () => {
  const ready = { ...task, revision: 55 };
  task = { ...task, status: "RESEARCHING", waiting_reason: null, revision: 54 };
  let reads = 0;
  server.use(
    http.get("*/api/tasks/review-18", () => {
      reads++;
      return HttpResponse.json(task);
    }),
  );
  const emit = (type: Schema["TaskEvent"]["type"], seq: number, payload: object) =>
    stream.onmessage!(new MessageEvent("message", {
      data: JSON.stringify({
        task_id: task.id, event_id: `evt-${seq}`, seq, type, payload, timestamp: task.updated_at,
      }),
    }));
  mount();
  await screen.findByText(/正在研究/);
  await waitFor(() => expect(stream?.onmessage).toBeTypeOf("function"));
  vi.useFakeTimers();
  try {
    await act(async () => {
      for (let revision = 1; revision <= task.revision; revision++) {
        emit("task.status_changed", revision, { status: "RESEARCHING", revision });
      }
      const notice = { kind: "source", job_id: "job", stage: "research", summary: "已记录来源" };
      emit("research.progress", 55, notice);
      emit("research.progress", 55, notice);
      await vi.advanceTimersByTimeAsync(200);
    });
    expect(reads).toBe(1);
    expect(screen.getAllByText(/已记录来源/)).toHaveLength(1);
  } finally {
    vi.useRealTimers();
  }
  task = ready;
  emit("plan.updated", 56, { version: plan!.reference });
  emit("task.status_changed", 57, { status: task.status, revision: task.revision });
  expect(await boxes()).toHaveLength(2);
  expect(reads).toBe(2);
});

it.each(["history", "live"])("restores two rounds across overlapping %s and reconnected events", async mode => {
  const ready = task;
  task = { ...task, status: "RESEARCHING", waiting_reason: null, revision: 3 };
  const event = (seq: number, type: string, payload: object) => ({
    seq, event_id: "e" + seq, task_id: task.id, timestamp: task.updated_at, type, payload,
  });
  const rows = [
    event(1, "task.status_changed", { status: task.status, revision: 3 }),
    ...[["round", "补充检索第 1 轮"], ["tool", "研究工具调用已记录。", "search_public"], ["round", "补充检索第 2 轮"],
      ["tool", "研究工具调用已记录。", "search_public"],
      ["tool", "研究工具调用已记录。", "update_plan"], ["tool", "研究工具调用已记录。", "update_goal_facts"],
      ["tool", "研究工具调用已记录。", "set_direction"], ["source", "已记录一条公开来源。"],
      ["feedback_summary", "补研方案：新增 1，保留 1，排除 1"]]
      .map(([kind, summary, tool], i) => event(i + 2, "research.progress", {
        stage: "research", job_id: "uc02", kind, summary,
        ...(kind === "tool" && { tool, outcome: "completed" }),
      })),
  ];
  server.use(http.get("*/api/tasks/:id/events", () =>
    HttpResponse.json({ items: mode === "history" ? rows : [], next_cursor: null })));
  mount();
  await screen.findByText(/正在研究/);
  await waitFor(() => expect(stream.onmessage).toBeTypeOf("function"));
  const emit = (row: object) => stream.onmessage!(new MessageEvent("message", { data: JSON.stringify(row) }));
  if (mode === "live") rows.slice(0, 4).forEach(emit);
  await screen.findByText("补充检索第 2 轮");
  const summary = screen.getByText(/第 1 轮研究/).closest("summary")!;
  await userEvent.click(summary);
  const previous = stream;
  act(() => stream.onerror!());
  await click("重新连接");
  await waitFor(() => expect(stream).not.toBe(previous));
  expect(stream.url).toContain("after_seq=" + (mode === "history" ? rows.length : 4));
  rows.slice(3).forEach(emit);
  await screen.findByText("补研方案：新增 1，保留 1，排除 1");
  expect(summary.closest("details")!.open).toBe(false);
  await userEvent.click(summary);
  const list = await screen.findByRole("list", { name: "第 1 轮研究" });
  expect(list.children).toHaveLength(rows.length - 1);
  expect(list.textContent).toMatch(/第 1 轮.*检索公开资料.*第 2 轮.*检索公开资料.*更新计划.*更新目标信息.*确定讨论方向.*公开来源.*排除 1/);
  task = ready;
  emit(publication(plan!.reference, rows.length + 1));
  emit(event(rows.length + 2, "task.status_changed", { revision: ready.revision, status: ready.status }));
  expect(await boxes()).toHaveLength(2);
  expect(sent).toEqual([]);
});

it("keeps feedback counts in the collapsed trace and shows reasons only for the matching job", async () => {
  const counts = "补研方案：新增 1，保留 1，排除 1";
  const reasons = ["补研依据：旧稿第 1 项按用户要求保留", "补研依据：旧稿第 2 项按补充条件排除",
    "补研依据：新版第 2 项由公开证据支持"];
  const items = [counts, counts, ...reasons].map((summary, i) => ({
    seq: i + 1, event_id: "e" + i, task_id: task.id, timestamp: task.updated_at, type: "research.progress",
    payload: { stage: "research", job_id: i === 0 ? "legacy" : "current", kind: "feedback_summary", summary },
  }));
  server.use(http.get("*/api/tasks/:id/events", () => HttpResponse.json({ items, next_cursor: null })));
  mount();
  await boxes();
  const current = (await screen.findByText(/第 2 轮研究/)).closest("summary")!;
  expect(current.textContent).toContain(counts);
  await userEvent.click(current);
  const list = await screen.findByRole("list", { name: "第 2 轮研究" });
  for (const reason of reasons) expect(within(list).getByText(reason)).toBeTruthy();
  expect(screen.queryByText(/未提供逐项/)).toBeNull();
  await userEvent.click(screen.getByText(/第 1 轮研究/));
  expect(await screen.findByText(/未提供逐项/)).toBeTruthy();
});

it("starts reading the plan when the shared task moves out of research", async () => {
  const ready = task;
  task = { ...task, status: "RESEARCHING", waiting_reason: null, revision: 3 };
  let reads = 0;
  server.use(
    http.get("*/api/tasks/review-18/plan", () => {
      reads++;
      return task.status === "RESEARCHING"
        ? new HttpResponse(null, { status: 404 })
        : HttpResponse.json(plan);
    }),
  );
  const client = mount();
  await screen.findByText(/正在研究/);
  expect(reads).toBe(0);
  task = ready;
  await client.invalidateQueries({ queryKey: ["task", task.id] });
  expect(await boxes()).toHaveLength(2);
  expect(reads).toBe(1);
});

it("keeps a missing draft, failed task, and transport error distinct", async () => {
  plan = null;
  mount();
  await screen.findByText("任务已进入确认阶段，但未能读取方案");
  task = { ...task, status: "FAILED", waiting_reason: null };
  await click("刷新研究结果");
  await screen.findByText("任务失败，未取得研究草稿");
  server.use(
    http.get("*/api/tasks/review-18/plan", () =>
      HttpResponse.json({ detail: { message: "无法读取研究结果" } }, { status: 500 }),
    ),
  );
  await click("刷新研究结果");
  await screen.findByText("无法读取研究结果");
  expect(screen.queryByRole("checkbox")).toBeNull();
});

it.each(["reviewable", "needs_input"] as const)(
  "restores questions and warnings alongside a %s result",
  async (status) => {
    task.research_status = status;
    if (status === "needs_input") {
      task.waiting_reason = "research_followup";
      plan = null;
    }
    const result: Schema["ResearchOutcome"] = {
      job_id: "research-18",
      created_at: task.updated_at,
      status,
      questions: ["请确认输入文件的列名。"],
      warnings: ["部分社区来源暂时不可用。"],
      sources: [],
    };
    server.use(
      http.get("*/api/tasks/review-18/research-outcome", () => HttpResponse.json(result)),
    );
    mount();
    const questions = await screen.findByRole("region", { name: "研究追问" });
    expect(questions.textContent).toContain(result.questions[0]);
    expect(screen.getByText(result.warnings[0])).toBeTruthy();
    if (status === "reviewable") {
      await userEvent.click((await boxes())[0]);
      expect(button().disabled).toBe(false);
    } else {
      expect(screen.queryByRole("checkbox")).toBeNull();
      expect(screen.queryByText("冻结资料包并执行")).toBeNull();
    }
  },
);

it.each([
  ["WAITING_USER", "research_followup", "not_found"],
  ["WAITING_USER", "budget_exhausted", "budget_exhausted"],
  ["FAILED", null, "failed"],
] as const)("routes %s (%s, %s) to the research outcome", (status, waiting_reason, research_status) => {
  const summary = { ...task, status, waiting_reason, research_status };
  expect(taskStage(summary)).toBe("research");
  expect(taskPath(summary)).toBe("/tasks/review-18/research");
  expect(taskActionLabel(summary)).toBe("查看研究结果");
});

it("requires an explicit choice even with a single candidate and no external evidence", async () => {
  plan!.candidates = [plan!.candidates[1]];
  plan!.source_evidence = [];
  mount();
  const [only] = await boxes();
  expect(only.checked).toBe(false);
  expect(screen.queryByText(/可多选/)).toBeNull();
  expect(screen.queryByRole("button", { name: /全部来源/ })).toBeNull();
  expect(button().disabled).toBe(true);
  only.focus();
  await userEvent.keyboard(" ");
  expect(button().disabled).toBe(false);
});

it("does not offer execution for empty candidates", async () => {
  plan!.candidates = [];
  plan!.source_evidence = [];
  mount();
  await screen.findByText("未找到可用方案");
  expect(screen.queryByRole("checkbox")).toBeNull();
  expect(button().disabled).toBe(true);
});

it.each(["goal", "task"])("makes a mismatched %s reference read-only", async (mismatch) => {
  if (mismatch === "goal") goal.version++;
  else task.goal_version = { ...task.goal_version!, content_hash: "e".repeat(64) };
  mount();
  await screen.findByText(/无法核对目标版本/);
  expect(screen.queryByRole("checkbox")).toBeNull();
  expect(screen.queryByText("冻结资料包并执行")).toBeNull();
  expect(sent).toHaveLength(0);
});

it("discards prior decisions even if a mismatched goal is restored", async () => {
  const client = mount();
  await userEvent.click((await boxes())[0]);
  goal.version++;
  await client.invalidateQueries({ queryKey: ["goal", task.id] });
  await screen.findByText(/无法核对目标版本/);
  goal.version--;
  await client.invalidateQueries({ queryKey: ["goal", task.id] });
  expect((await boxes()).every((box) => !box.checked)).toBe(true);
  expect(button().disabled).toBe(true);
});

it("clears checks when the draft hash changes at the same version", async () => {
  const client = mount();
  await userEvent.click((await boxes())[0]);
  plan!.reference.content_hash = "d".repeat(64);
  await client.invalidateQueries({ queryKey: ["plan", task.id] });
  await screen.findByText(/当前草稿与发布记录不一致/);
  expect(screen.queryByRole("checkbox")).toBeNull();
  await click(/重试/);
  await screen.findByText("已选 0 / 2 项");
  expect(button().disabled).toBe(true);
});

it("reloads after conflict and asks for a new explicit decision without retrying", async () => {
  server.use(
    http.post("*/api/tasks/review-18/plan/confirm", async ({ request }) => {
      sent.push((await request.json()) as Schema["PlanConfirmationRequest"]);
      task.revision++;
      plan!.reference = { ...plan!.reference, version: 2, content_hash: "d".repeat(64) };
      return HttpResponse.json({ detail: { message: "stale_confirmation" } }, { status: 409 });
    }),
  );
  mount();
  await userEvent.click((await boxes())[0]);
  await userEvent.click(button());
  await screen.findByText(/请重新审阅当前版本/);
  expect(screen.getByText("v2 · 草稿")).toBeTruthy();
  expect(screen.getByText("已选 0 / 2 项")).toBeTruthy();
  expect(button().disabled).toBe(true);
  expect(sent).toHaveLength(1);
});

it.each([true, false])(
  "reads frozen selections from the package, draft available %s",
  async (available) => {
    const draft = plan!;
    task = {
      ...task,
      status: "EXECUTING",
      waiting_reason: null,
      latest_run_id: "r1",
      package_version: { ...plan!.reference, content_hash: "e".repeat(64) },
    };
    server.use(http.get("*/api/tasks/review-18/research/versions", () => HttpResponse.json({
      revision: task.revision, drafts: [], goals: [goal],
      packages: [{ package: {
        ...draft, ...task.package_version, task_id: task.id, package_id: draft.reference.object_id,
        selected_candidate_ids: [draft.candidates[1].candidate_id],
        verification_oracle: { ...draft.verification_oracle, acceptance_assertions: ["正式判据"] },
      }, run_ids: ["r0", "r1"] }],
    })));
    if (!available) plan = null;
    mount();
    await screen.findByText("资料包 v1 · 已冻结");
    if (available) await screen.findByText(plan!.candidates[0].title);
    await screen.findByText("已选 · " + draft.candidates[1].title);
    expect(screen.queryByText("已选 · " + draft.candidates[0].title)).toBeNull();
    expect(screen.getByText("正式判据")).toBeTruthy();
    expect(screen.getByText("复现步骤与验证文件")).toBeTruthy();
    expect(screen.getByRole("link", { name: "本版本第 1 次运行 · 查看报告" }).getAttribute("href")).toBe("/tasks/review-18/report?run=r0");
    expect(screen.getByRole("link", { name: "查看执行阶段" }).getAttribute("href")).toBe(
      "/tasks/review-18/execution",
    );
    expect(screen.queryByRole("checkbox")).toBeNull();
    expect(screen.queryByText("冻结资料包并执行")).toBeNull();
  },
);

it("withholds package choices and execution links when the official hash differs", async () => {
  task = { ...task, status: "EXECUTING", waiting_reason: null, latest_run_id: "r1",
    package_version: { ...plan!.reference, content_hash: "e".repeat(64) } };
  server.use(http.get("*/api/tasks/review-18/research/versions", () => HttpResponse.json({
    revision: task.revision, drafts: [], goals: [goal], packages: [{ package: {
      ...plan, ...plan!.reference, task_id: task.id, package_id: plan!.reference.object_id,
      selected_candidate_ids: [plan!.candidates[0].candidate_id],
    }, run_ids: ["r1"] }],
  })));
  mount();
  await screen.findByText(/无法核对正式资料包/);
  expect(screen.queryByRole("link", { name: "查看执行阶段" })).toBeNull();
  expect(screen.queryByText(/^已选 · /)).toBeNull();
});

it("targets a candidate without silently keeping or approving it, locks while sending and handles budget wait", async () => {
  const submitted: Schema["ResearchFeedback"][] = [];
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  server.use(http.post("*/api/tasks/review-18/research/feedback", async ({ request }) => {
    submitted.push(await request.json() as Schema["ResearchFeedback"]);
    await gate;
    plan = null;
    task = { ...task, revision: 5, waiting_reason: "budget_exhausted" };
    return HttpResponse.json({ task_id: task.id, revision: 5, status: task.status, waiting_reason: task.waiting_reason, job_id: null });
  }));
  mount();
  const user = userEvent.setup();
  const [first, second] = plan!.candidates;
  await user.click((await boxes())[1]);
  await click("针对这项补充 · " + first.title);
  const dialog = within(screen.getByRole("dialog"));
  const field = dialog.getByLabelText<HTMLTextAreaElement>("补充要求");
  expect(field.value).toBe(`针对「${first.title}」`);
  expect(dialog.queryByText(new RegExp(first.candidate_id))).toBeNull();
  expect(dialog.getAllByRole<HTMLInputElement>("checkbox").every(c => !c.checked)).toBe(true);
  await user.type(field, "再找兼容 1.5 的方案");
  await user.click(dialog.getByLabelText(second.title));
  await user.dblClick(dialog.getByRole("button", { name: "提交补研" }));
  await waitFor(() => expect(submitted).toHaveLength(1));
  expect(submitted[0]).toEqual({ action: "research", command_id: expect.any(String), feedback: field.value,
    draft_version: plan!.reference, goal_version: task.goal_version, expected_revision: 4,
    keep_candidate_ids: [second.candidate_id] });
  await user.keyboard("{Escape}");
  expect(button().disabled).toBe(true);
  expect(screen.getByRole<HTMLButtonElement>("button", { name: "补充研究" }).disabled).toBe(true);
  release();
  await screen.findByText(/已记录要求，等待预算审批/);
  expect(screen.queryByText("冻结资料包并执行")).toBeNull();
  expect(sent).toHaveLength(0);
});

it.each(["needs_input", "not_found"] as const)("answers %s by job, without authorizing a candidate", async status => {
  task = { ...task, waiting_reason: "research_followup", research_status: status };
  plan = null;
  let body: Schema["ResearchFeedback"] | undefined;
  server.use(
    http.get("*/api/tasks/review-18/research-outcome", () => HttpResponse.json({
      job_id: "unanswered", status, questions: ["兼容版本？"], sources: [], warnings: [],
    })),
    http.post("*/api/tasks/review-18/research/feedback", async ({ request }) => {
      body = await request.json() as Schema["ResearchFeedback"];
      task = { ...task, status: "RESEARCHING", revision: 5, waiting_reason: null };
      return HttpResponse.json({ task_id: task.id, revision: 5, status: task.status, waiting_reason: null, job_id: "new" });
    }),
  );
  mount();
  await screen.findByText("兼容版本？");
  await click("补充条件并继续研究");
  await userEvent.type(screen.getByLabelText("补充要求"), "pandas 1.5");
  await click("提交补研");
  await screen.findByText(/正在研究/);
  expect(body).toEqual({ action: "research", command_id: expect.any(String), feedback: "pandas 1.5",
    research_job_id: "unanswered", goal_version: task.goal_version, expected_revision: 4, keep_candidate_ids: [] });
  expect(sent).toHaveLength(0);
});

it("invalidates both decisions when a feedback submission loses a race", async () => {
  let posts = 0;
  server.use(http.post("*/api/tasks/review-18/research/feedback", () => {
    posts++;
    task.revision++;
    plan!.reference.version++;
    return HttpResponse.json({ detail: { code: "stale_revision", message: "版本冲突" } }, { status: 409 });
  }));
  mount();
  await userEvent.click((await boxes())[0]);
  await click("补充研究");
  await userEvent.type(screen.getByLabelText("补充要求"), "请重查");
  await click("提交补研");
  await screen.findByText(/反馈未生效/);
  await screen.findByText("v2 · 草稿");
  expect(screen.queryByRole("dialog")).toBeNull();
  expect((await boxes()).every(box => !box.checked)).toBe(true);
  expect(posts).toBe(1);
  expect(sent).toHaveLength(0);
});

it("requires a new goal confirmation and clears requested keeps for a method change", async () => {
  let command: Schema["ResearchFeedback"] | undefined;
  server.use(http.post("*/api/tasks/review-18/research/feedback", async ({ request }) => {
    command = await request.json() as Schema["ResearchFeedback"];
    task = { ...task, waiting_reason: "confirm_goal", revision: 5 };
    return HttpResponse.json({ task_id: task.id, status: task.status, revision: 5,
      waiting_reason: "confirm_goal", job_id: null });
  }));
  mount();
  await boxes();
  await click("补充研究");
  const dialog = within(screen.getByRole("dialog"));
  await userEvent.click(dialog.getByLabelText(plan!.candidates[0].title));
  await userEvent.type(dialog.getByLabelText("补充要求"), "改用新方法");
  await userEvent.click(dialog.getByLabelText(/需要更改目标/));
  await click("创建目标新版本");
  await screen.findByRole("link", { name: "返回对话审阅目标" });
  expect(command).toMatchObject({ action: "revise_goal", keep_candidate_ids: [], draft_version: plan!.reference });
  expect(screen.queryByText("冻结资料包并执行")).toBeNull();
  expect(sent).toHaveLength(0);
});

it("discards a feedback form if another tab replaces the draft during editing", async () => {
  const client = mount();
  await userEvent.click((await boxes())[0]);
  await click("补充研究");
  await userEvent.type(screen.getByLabelText("补充要求"), "保留旧方案");
  task.revision += 2;
  plan!.reference.version++;
  await client.invalidateQueries({ queryKey: ["task", task.id] });
  await screen.findByText(/草稿已更新至 v2/);
  expect(screen.queryByRole("dialog")).toBeNull();
  expect((await boxes()).every(box => !box.checked)).toBe(true);
  await click("补充研究");
  expect(screen.getByLabelText<HTMLTextAreaElement>("补充要求").value).toBe("");
  expect(sent).toHaveLength(0);
});

it("leaves the next task intact when a previous feedback receipt arrives late", async () => {
  let release!: () => void;
  const gate = new Promise<void>(resolve => { release = resolve; });
  const other = { ...task, id: "other", title: "另一个任务", goal_version: samplePlan("other").goal_version };
  server.use(
    http.get("*/api/tasks/other", () => HttpResponse.json(other)),
    http.get("*/api/tasks/other/goal", () => HttpResponse.json(sampleGoal("other"))),
    http.get("*/api/tasks/other/plan", () => HttpResponse.json(samplePlan("other"))),
    http.post("*/api/tasks/review-18/research/feedback", async () => {
      await gate;
      return HttpResponse.json({ task_id: task.id, status: "RESEARCHING", revision: 5, waiting_reason: null, job_id: "late" });
    }),
  );
  const client = mount();
  await boxes();
  await click("补充研究");
  await userEvent.type(screen.getByLabelText("补充要求"), "旧任务");
  await click("提交补研");
  await waitFor(() => expect(client.isMutating()).toBe(1));
  await click("切换任务");
  await screen.findByRole("heading", { name: "另一个任务" });
  await userEvent.click((await boxes())[0]);
  release();
  await waitFor(() => expect(client.isMutating()).toBe(0));
  expect((await boxes())[0].checked).toBe(true);
  expect(screen.getByTestId("path").textContent).toBe("/tasks/other/research");
  expect(screen.queryByText(/补充要求已受理/)).toBeNull();
  expect(sent).toHaveLength(0);
});

it("isolates another task from a late confirmation response", async () => {
  let release!: () => void;
  const gate = new Promise<void>((resolve) => {
    release = resolve;
  });
  const other = {
    ...task,
    id: "other",
    title: "另一个任务",
    goal_version: samplePlan("other").goal_version,
  };
  server.use(
    http.get("*/api/tasks/other", () => HttpResponse.json(other)),
    http.get("*/api/tasks/other/goal", () => HttpResponse.json(sampleGoal("other"))),
    http.get("*/api/tasks/other/plan", () => HttpResponse.json(samplePlan("other"))),
    http.post("*/api/tasks/review-18/plan/confirm", async () => {
      await gate;
      task = {
        ...task,
        status: "EXECUTING",
        revision: 5,
        waiting_reason: null,
        latest_run_id: "r1",
        package_version: plan!.reference,
      };
      return HttpResponse.json({ task });
    }),
  );
  const client = mount();
  await userEvent.click((await boxes())[0]);
  await userEvent.click(button());
  await waitFor(() => expect(client.isMutating()).toBe(1));
  await click("切换任务");
  await screen.findByRole("heading", { name: "另一个任务" });
  expect((await boxes()).every((b) => !b.checked)).toBe(true);
  release();
  await waitFor(() => expect(client.isMutating()).toBe(0));
  expect(client.getQueryData(["task", task.id])).toMatchObject({ status: "EXECUTING" });
  expect(screen.getByTestId("path").textContent).toBe("/tasks/other/research");
});
it("keeps one stream between chat and review and separates legacy, job and run audits", async () => {
  const rows = Array.from({ length: 12 }, (_, i) => ({
    task_id: task.id, timestamp: task.updated_at, event_id: "p" + i, seq: 3 * i + 1,
    type: "research.progress", run_id: null,
    payload: {
      stage: "research", job_id: i === 0 ? null : i < 11 ? "job-a" : "job-b",
      kind: i === 11 ? "degraded" : i < 3 ? "tool" : "source",
      summary: i === 11 ? "部分公开来源不可用" : "已记录一条公开来源。",
      tool: i < 3 ? "search_public" : null,
      outcome: i === 0 ? "denied" : i === 1 ? "failed" : i === 2 ? "completed" : null,
    },
  }));
  const logs = ["execution read_file denied", "execution read_file denied private-data"].map((message, i) => ({
    task_id: task.id, timestamp: task.updated_at, event_id: "log-" + i, seq: 42 + i,
    type: "log", run_id: "run-1", payload: { channel: "system", message },
  }));
  server.use(http.get("*/api/tasks/review-18/events", () =>
    HttpResponse.json({ items: [...rows, ...logs], next_cursor: null }),
  ));
  mount("chat");
  await screen.findByText("早期研究记录 · 1 条");
  expect(screen.getByText("第 1 轮研究 · 10 条")).toBeTruthy();
  expect(screen.getByText("读取文件")).toBeTruthy();
  expect(screen.getAllByText("拒绝")).toHaveLength(2);
  expect(screen.getByText("失败")).toBeTruthy();
  expect(screen.getByText("完成")).toBeTruthy();
  expect(screen.queryByText(/private-data/)).toBeNull();
  const original = stream;
  await userEvent.click(screen.getByRole("link", { name: /02.*研究/ }));
  await boxes();
  expect(stream).toBe(original);
  expect(screen.getByText("第 2 轮研究 · 1 条")).toBeTruthy();
  expect(screen.getByText("部分公开来源不可用")).toBeTruthy();
  expect(screen.queryByText("read_file")).toBeNull();
  expect(sent).toHaveLength(0);
});

function publication(reference: Schema["VersionRef"], seq: number) {
  return {
    task_id: task.id, event_id: `plan-${seq}`, type: "plan.updated",
    seq, timestamp: task.updated_at, payload: { version: reference },
  };
}

function reviseScope() {
  task = {
    ...task, status: "WAITING_USER", waiting_reason: "confirm_package", revision: 6, latest_run_id: "run-1",
    package_version: { ...plan!.reference, content_hash: "c".repeat(64) },
  };
  plan = {
    ...plan!,
    reference: { ...plan!.reference, version: 2, content_hash: "d".repeat(64) },
    execution_scope: { ...plan!.execution_scope, writable_paths: ["changed.py"] },
  };
}

it("clears old choices and submits only the explicitly reviewed scope after live revision", async () => {
  mount();
  await userEvent.click((await boxes())[0]);
  expect(button().disabled).toBe(false);
  await waitFor(() => expect(stream.onmessage).toBeTypeOf("function"));
  reviseScope();
  for (const event of [
    publication(plan!.reference, 1),
    {
      task_id: task.id, event_id: "waiting", seq: 2, type: "task.status_changed",
      timestamp: task.updated_at, payload: { status: task.status, waiting_reason: task.waiting_reason, revision: 6 },
    },
  ]) {
    stream.onmessage!(new MessageEvent("message", { data: JSON.stringify(event) }));
  }
  await screen.findByText("changed.py");
  await screen.findByText("资料包 v1 · 已冻结");
  await screen.findByText("v2 · 草稿");
  const choices = await boxes();
  expect(screen.getAllByRole("button", { name: "版本与勾选记录" })).toHaveLength(1);
  expect(choices.every(box => !box.checked)).toBe(true);
  expect(button().disabled).toBe(true);
  expect(sent).toHaveLength(0);
  await userEvent.click(choices[1]);
  await userEvent.click(button());
  await waitFor(() => expect(sent).toEqual([{
    expected_revision: 6, reviewed: plan!.reference,
    selected_candidate_ids: [plan!.candidates[1].candidate_id],
  }]));
});

it("refreshes the frozen page on approval even before the new event arrives", async () => {
  task = {
    ...task, status: "EXECUTING", waiting_reason: null, revision: 5, latest_run_id: "run-1",
    package_version: { ...plan!.reference, content_hash: "c".repeat(64) },
  };
  const pending = {
    request_id: "scope", task_id: task.id, revision: 5, status: "pending", source: "plan_change",
    reason: "扩大写入范围", allowed_actions: ["request_revision", "deny"], artifacts: [],
  };
  const items = [publication(plan!.reference, 1)];
  let decision: Schema["DecisionInput"] | undefined;
  server.use(
    http.get("*/api/tasks/:id/events", () => HttpResponse.json({ items, next_cursor: null })),
    http.get("*/api/tasks/:id/approvals", () => HttpResponse.json(decision ? [] : [pending])),
    http.post("*/api/tasks/:id/approvals/scope/decision", async ({ request }) => {
      decision = await request.json() as Schema["DecisionInput"];
      reviseScope();
      return HttpResponse.json({ ...pending, status: "resolved", decision: decision.action });
    }),
    http.get("*/api/tasks/:id/research/versions", () => HttpResponse.json({
      revision: task.revision, drafts: [{ draft: plan, confirmable: true }], goals: [], packages: [],
    })),
  );
  mount();
  await screen.findByText("reproduce.py", { selector: "code" });
  expect(screen.queryByRole("checkbox")).toBeNull();
  await click("人工审批");
  await userEvent.type(await screen.findByLabelText("决策理由"), "核对新版");
  await click("要求换版");
  await screen.findByText("暂无审批请求");
  await click("关闭");
  expect(decision).toMatchObject({ expected_revision: 5, action: "request_revision" });
  await screen.findByText("changed.py");
  expect((await boxes()).every(box => !box.checked)).toBe(true);
  expect(sent).toHaveLength(0);
});

it.each(["current", "legacy"] as const)("reopens the revised draft with %s event history", async (history) => {
  const items = [publication(plan!.reference, 1)];
  reviseScope();
  if (history === "current") items.push(publication(plan!.reference, 2));
  server.use(
    http.get("*/api/tasks/:id/events", () => HttpResponse.json({ items, next_cursor: null })),
    http.get("*/api/tasks/:id/research/versions", () => HttpResponse.json({
      revision: task.revision, drafts: [{ draft: plan, confirmable: true }], goals: [], packages: [],
    })),
  );
  mount();
  await waitFor(() => expect(stream.onmessage).toBeTypeOf("function"));
  await screen.findByText("changed.py");
  expect((await boxes()).every(box => !box.checked)).toBe(true);
  expect(screen.getByText("v2 · 草稿")).toBeTruthy();
  expect(button().disabled).toBe(true);
  expect(sent).toHaveLength(0);
});

it.each(["stale revision", "read-only", "different hash", "conflicting event"])(
  "rejects a replacement without a matching publication or confirmation record (%s)", async (reason) => {
    const items = [publication(plan!.reference, 1)];
    reviseScope();
    const different = { ...plan!.reference, content_hash: "f".repeat(64) };
    if (reason === "conflicting event") items.push(publication(different, 2));
    const draft = reason === "different hash" ? { ...plan, reference: different } : plan;
    server.use(
      http.get("*/api/tasks/:id/events", () => HttpResponse.json({ items, next_cursor: null })),
      http.get("*/api/tasks/:id/research/versions", () => HttpResponse.json({
        revision: reason === "stale revision" ? 5 : 6,
        drafts: [{ draft, confirmable: reason !== "read-only" }], goals: [], packages: [],
      })),
    );
    mount();
    await screen.findByText(/当前草稿与发布记录不一致/);
    expect(screen.queryByRole("checkbox")).toBeNull();
    expect(sent).toHaveLength(0);
  },
);

it("keeps the frozen draft read-only while waiting for the replacement", async () => {
  task.package_version = { ...plan!.reference, content_hash: "c".repeat(64) };
  mount();
  await screen.findByText(plan!.candidates[0].title);
  expect(screen.queryByRole("checkbox")).toBeNull();
  expect(screen.queryByText("冻结资料包并执行")).toBeNull();
});

it("rejects stale draft contents until REST matches the replayed plan reference", async () => {
  const published = { ...plan!.reference, content_hash: "f".repeat(64) };
  server.use(http.get("*/api/tasks/review-18/events", () => HttpResponse.json({
    items: [publication(published, 215)],
    next_cursor: null,
  })));
  mount();
  await screen.findByText(/当前草稿与发布记录不一致/);
  expect(screen.queryByRole("checkbox")).toBeNull();
  plan!.reference = published;
  await userEvent.click(screen.getByRole("button", { name: /重试/ }));
  expect((await boxes()).every((b) => !b.checked)).toBe(true);
  expect(sent).toHaveLength(0);
});
