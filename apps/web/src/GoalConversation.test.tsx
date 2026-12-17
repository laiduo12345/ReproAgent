// @vitest-environment jsdom
import { installTestDialog } from "./mocks/dialog-test";
import { TaskEventProvider } from "./TaskEventProvider";
import {
  afterAll,
  afterEach,
  beforeAll,
  beforeEach,
  expect,
  it,
  vi,
} from "vitest";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, useLocation, useNavigate } from "react-router-dom";
import { http, HttpResponse } from "msw";
import { setupServer } from "msw/node";
import { GoalConversation } from "./GoalConversation";
import { App } from "./App";
import { api } from "./api/client";
import { goalReference, type Schema } from "./api/contracts";
import { sampleGoal } from "./mocks/pandas";
import { catalogHandlers } from "./mocks/catalog";
import { handlers } from "./mocks/handlers";
import { useWorkspace } from "./store";

let task: Schema["TaskDetail"];
let goal: Schema["GoalCardVersion"] | null;
let messages: Schema["TaskMessage"][];
let creates: unknown[];
let posts: Schema["MessageCreateRequest"][];
let confirmations: Schema["ConfirmationRequest"][];
let goalPatches: Schema["GoalUpdateRequest"][];
let uploads: { name: string; text: string | null }[];
let imports: unknown[];

class Stream {
  static instances: Stream[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onerror: (() => void) | null = null;
  close = vi.fn();
  constructor(public url: string) {
    Stream.instances.push(this);
  }
  emit(type: Schema["TaskEvent"]["type"], seq: number) {
    this.onmessage?.(
      new MessageEvent("message", {
        data: JSON.stringify({
          type,
          timestamp: task.updated_at,
          run_id: type === "log" ? "r1" : null,
          payload: type === "log" ? { message: "test log" }
            : type === "message.added" ? { message_id: "msg-" + seq }
            : type === "goal.updated" ? { version: goalReference(goal!) }
            : { status: task.status, revision: task.revision + 1 },
          seq,
          task_id: task.id,
          event_id: `evt-${seq}`,
        }),
      }),
    );
  }
}

const message = (text: string): Schema["TaskMessage"] => ({
  message_id: `msg-${messages.length}`,
  role: "user",
  text,
  created_at: task.created_at,
  attachments: [],
});

const freeze = () => {
  task = {
    ...task,
    status: "RESEARCHING",
    waiting_reason: null,
    revision: task.revision + 1,
    goal_version: goalReference(goal!),
  };
};

const server = setupServer(
  ...catalogHandlers,
  http.get("*/api/health", () => HttpResponse.json({ status: "ok" })),
  http.get("*/api/tasks", () => HttpResponse.json([task])),
  http.get("*/api/tasks/:id/events", () => HttpResponse.json({ items: [], next_cursor: null })),
  http.get("*/api/tasks/t17", () => HttpResponse.json(task)),
  http.get("*/api/tasks/t17/approvals", () => HttpResponse.json([])),
  http.get("*/api/tasks/t17/messages", () => HttpResponse.json(messages)),
  http.get("*/api/tasks/t17/goal", () =>
    goal ? HttpResponse.json(goal) : new HttpResponse(null, { status: 404 }),
  ),
  http.patch("*/api/tasks/t17/goal", async ({ request }) => {
    const body = (await request.json()) as Schema["GoalUpdateRequest"];
    goalPatches.push(body);
    goal = {
      ...goal!,
      version: goal!.version + 1,
      goal: {
        ...goal!.goal,
        value: body.goal ?? goal!.goal.value,
      },
      observed_behavior: {
        ...goal!.observed_behavior,
        value: body.observed_behavior ?? goal!.observed_behavior.value,
      },
      expected_behavior: {
        ...goal!.expected_behavior,
        value: body.expected_behavior ?? goal!.expected_behavior.value,
      },
    };
    task = { ...task, revision: task.revision + 1 };
    return HttpResponse.json(goal);
  }),
  http.post("*/api/tasks", async ({ request }) => {
    const body = (await request.json()) as Schema["TaskCreateRequest"];
    creates.push(body);
    if (body.prompt) messages.push(message(body.prompt));
    return HttpResponse.json(task, { status: 201 });
  }),
  http.post("*/api/tasks/t17/messages", async ({ request }) => {
    const body = (await request.json()) as Schema["MessageCreateRequest"];
    posts.push(body);
    messages.push(message(body.text));
    if (body.reviewed_goal) freeze();
    return HttpResponse.json(messages.at(-1), { status: 201 });
  }),
  http.post("*/api/tasks/t17/goal/confirm", async ({ request }) => {
    confirmations.push((await request.json()) as Schema["ConfirmationRequest"]);
    freeze();
    return HttpResponse.json({ task });
  }),
  http.post("*/api/tasks/t17/attachments", async ({ request }) => {
    const form = await request.formData();
    const file = form.get("file") as File;
    const text = form.get("text");
    uploads.push({ name: file.name, text: typeof text === "string" ? text : null });
    const result = {
      ...message(typeof text === "string" && text ? text : file.name),
      attachments: [
        {
          artifact_id: "artifact1",
          filename: file.name,
          sha256: "a".repeat(64),
          size_bytes: file.size,
        },
      ],
    };
    messages.push(result);
    return HttpResponse.json(result, { status: 201 });
  }),
  http.post("*/api/tasks/t17/imports", async ({ request }) => {
    const body = (await request.json()) as { url: string };
    imports.push(body);
    const result = {
      ...message("<script>alert('source')</script>"),
      source: {
        platform: "github",
        kind: "issue",
        url: body.url,
        title: "公开讨论",
      },
    };
    messages.push(result as Schema["TaskMessage"]);
    return HttpResponse.json(result, { status: 201 });
  }),
);

beforeAll(() => {
  installTestDialog();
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
  vi.stubGlobal("EventSource", Stream);
});

beforeEach(() => {
  task = {
    id: "t17",
    title: "CSV 类型转换",
    status: "WAITING_USER",
    waiting_reason: "confirm_goal",
    revision: 4,
    created_at: "2026-12-11T01:00:00Z",
    updated_at: "2026-12-11T01:00:00Z",
  };
  goal = sampleGoal("t17", "msg-0");
  messages = [];
  messages.push(message("实际：id 变为 float64；预期：保留空值并使用 Int64"));
  creates = [];
  posts = [];
  confirmations = [];
  goalPatches = [];
  uploads = [];
  imports = [];
  Stream.instances = [];
  useWorkspace.setState({
    search: "",
    status: "",
    sidebarOpen: true,
    goalPanelOpen: true,
  });
});

afterEach(() => {
  cleanup();
  server.resetHandlers();
  vi.restoreAllMocks();
});

afterAll(() => {
  server.close();
  vi.unstubAllGlobals();
});

function Location() {
  const navigate = useNavigate();
  const location = useLocation();
  return (
    <>
      <output data-testid="location">{location.search}</output>
      <output data-testid="path">{location.pathname}</output>
      <button onClick={() => navigate(-1)}>后退</button>
      <button onClick={() => navigate(1)}>前进</button>
    </>
  );
}

function mountApp(entries: string[]) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const view = render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={entries}>
        <App />
        <Location />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { client, view };
}

function mountStandalone() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/tasks/t17/chat"]}>
        <TaskEventProvider task={task}>
          <GoalConversation taskId="t17" />
        </TaskEventProvider>
        <Location />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

const ready = async () => {
  const button = await screen.findByRole("button", {
    name: "确认目标并开始研究",
  });
  await waitFor(() =>
    expect((button as HTMLButtonElement).disabled).toBe(false),
  );
  return button;
};

it("creates once from home via Enter key, seamlessly navigates to /tasks/:id/chat, and restores on reload", async () => {
  const user = userEvent.setup();
  const { view } = mountApp(["/"]);
  const textbox = screen.getByRole("textbox", { name: "补充问题" });
  await user.type(textbox, "实际：转换异常；预期：Int64{Enter}");
  await ready();
  expect(screen.getByTestId("path").textContent).toBe("/tasks/t17/chat");
  expect(creates).toEqual([{ prompt: "实际：转换异常；预期：Int64" }]);
  expect(posts).toHaveLength(0);
  expect(Stream.instances[0].url).toBe(
    "/api/tasks/t17/events/stream?after_seq=0",
  );
  view.unmount();
  expect(Stream.instances[0].close).toHaveBeenCalledOnce();
  mountApp(["/tasks/t17/chat"]);
  await ready();
  expect(await screen.findByText("实际：转换异常；预期：Int64")).toBeTruthy();
  expect(creates).toHaveLength(1);
});

it("selects a model in the composer without sending or losing the first draft", async () => {
  mountApp(["/"]);
  const input = screen.getByLabelText<HTMLInputElement>("补充问题");
  await userEvent.type(input, "待发送的内容");
  const trigger = await screen.findByRole("button", { name: /Research Agent 模型 · demo-research/ });
  await userEvent.click(trigger);
  await userEvent.keyboard("{Escape}");
  expect(screen.queryByRole("menu")).toBeNull();
  await userEvent.click(trigger);
  await userEvent.click(await screen.findByRole("menuitemradio", { name: /demo-coder/ }));
  expect(document.activeElement).toBe(input);
  expect(creates).toHaveLength(0);
  expect(input.value).toBe("待发送的内容");
  await userEvent.keyboard("{Enter}");
  await ready();
  expect(creates).toEqual([{ prompt: "待发送的内容", model_selection: { research: "demo-coder" } }]);
});

it("waits for a task model change before immediate send and needs no second confirmation", async () => {
  let release!: () => void;
  const written = new Promise<void>(resolve => { release = resolve; });
  const changes: Schema["Switch"][] = [];
  server.use(http.put("*/api/tasks/t17/model-selection", async ({ request }) => {
    expect(request.headers.get("X-ReproAgent-Consent")).toContain("demo-coder");
    changes.push(await request.json() as Schema["Switch"]);
    await written;
    const before = await fetch("http://localhost/api/tasks/t17/model-selection").then(res => res.json());
    return HttpResponse.json({ ...before, selected: { ...before.selected, research: "demo-coder" }, revision: 2 });
  }));
  mountApp(["/tasks/t17/chat"]);
  await ready();
  const input = screen.getByLabelText("补充问题");
  await userEvent.type(input, "继续分析");
  await userEvent.click(await screen.findByRole("button", { name: /Research Agent 模型 · demo-research/ }));
  await userEvent.click(screen.getByRole("menuitemradio", { name: /demo-coder/ }));
  await userEvent.keyboard("{Enter}");
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(changes[0]).toMatchObject({ role: "research", model_id: "demo-coder", expected_selection_revision: 1 });
  expect(posts).toHaveLength(0);
  release();
  await waitFor(() => expect(posts).toEqual([{ text: "继续分析" }]));
});

it("does not authorize a changed destination while a second choice is queued", async () => {
  let release!: () => void;
  const writing = new Promise<void>(resolve => { release = resolve; });
  const changes: Schema["Switch"][] = [];
  server.use(http.put("*/api/tasks/t17/model-selection", async ({ request }) => {
    changes.push(await request.json() as Schema["Switch"]);
    await writing;
    const before: Schema["Selection"] = await fetch("http://localhost/api/tasks/t17/model-selection").then(res => res.json());
    for (const model of before.models) model.targets.research.fingerprint = "changed";
    return HttpResponse.json({ ...before, selected: { ...before.selected, research: "demo-coder" }, revision: 2 });
  }));
  mountApp(["/tasks/t17/chat"]);
  await ready();
  const input = screen.getByLabelText<HTMLTextAreaElement>("补充问题");
  await userEvent.type(input, "保留草稿");
  const trigger = await screen.findByRole("button", { name: /Research Agent 模型 · demo-research/ });
  await userEvent.click(trigger);
  await userEvent.click(screen.getByRole("menuitemradio", { name: /demo-coder/ }));
  await userEvent.click(trigger);
  await userEvent.click(screen.getByRole("menuitemradio", { name: /demo-execution/ }));
  release();
  expect(await screen.findByText("模型配置已变化，请重新选择。")).toBeTruthy();
  await userEvent.keyboard("{Enter}");
  expect(await screen.findByText("模型切换失败，请重新选择后发送。")).toBeTruthy();
  expect(changes).toHaveLength(1);
  expect(posts).toHaveLength(0);
  expect(input.value).toBe("保留草稿");
});

const consent = {
  code: "outbound_consent_required",
  message: "是否允许将本任务的描述和附件片段发送到配置的模型？",
  scope: "scope-for-this-task",
};

function requireConsent() {
  const scopes: (string | null)[] = [];
  server.use(
    http.post("*/api/tasks", async ({ request }) => {
      creates.push(await request.json());
      const scope = request.headers.get("X-ReproAgent-Consent");
      scopes.push(scope);
      return scope === consent.scope
        ? HttpResponse.json(task, { status: 201 })
        : HttpResponse.json({ detail: consent }, { status: 403 });
    }),
  );
  return scopes;
}

it("asks before retrying chat creation and sends the approved scope only once", async () => {
  const scopes = requireConsent();
  mountApp(["/"]);
  await userEvent.type(screen.getByLabelText("补充问题"), "修复类型{Enter}");
  await screen.findByText(consent.message);
  expect(scopes).toEqual([null]);
  await userEvent.click(screen.getByRole("button", { name: "同意并创建任务" }));
  await ready();
  expect(scopes).toEqual([null, consent.scope]);
  expect(creates).toEqual([{ prompt: "修复类型" }, { prompt: "修复类型" }]);
  expect(screen.getByTestId("path").textContent).toBe("/tasks/t17/chat");
});

it("keeps the manual form and sends no second request when consent is declined", async () => {
  const scopes = requireConsent();
  server.use(
    http.get("*/api/dashboard/summary", () => HttpResponse.json({
      waiting_confirmation: 1, executing: 0, queued: 0, sandbox_usage: { used: 0, capacity: 1 },
    })),
  );
  mountApp(["/tasks"]);
  const user = userEvent.setup();
  await user.click(screen.getByRole("button", { name: "传统表单新建" }));
  const title = screen.getByLabelText("任务标题") as HTMLInputElement;
  await user.type(title, "修复类型");
  await user.click(screen.getByRole("button", { name: "提交草稿" }));
  await screen.findByText(consent.message);
  await user.keyboard("{Escape}");
  await screen.findByText("已取消外发授权，未创建任务。");
  expect(scopes).toEqual([null]);
  expect(title.value).toBe("修复类型");
  expect(screen.getByTestId("path").textContent).toBe("/tasks");
});

it("stops after a rejected retry and never reuses consent for a new task", async () => {
  const scopes: (string | null)[] = [];
  const confirm = vi.fn().mockResolvedValueOnce(true).mockResolvedValue(false);
  server.use(
    http.post("*/api/tasks", ({ request }) => {
      scopes.push(request.headers.get("X-ReproAgent-Consent"));
      return HttpResponse.json({ detail: consent }, { status: 403 });
    }),
  );
  await expect(api.createTask({}, confirm)).rejects.toMatchObject({ status: 403 });
  expect(confirm).toHaveBeenCalledOnce();
  await expect(api.createTask({}, confirm)).rejects.toThrow(/已取消/);
  expect(scopes).toEqual([null, consent.scope, null]);
});

it.each([{ ...consent, scope: null }, { ...consent, scope: " " }, { ...consent, message: "" }, { ...consent, code: "outbound_denied" }])(
  "does not ask for consent on a 403 without a valid challenge",
  async (detail) => {
    const confirm = vi.fn().mockResolvedValue(false);
    server.use(
      http.post("*/api/tasks", () => HttpResponse.json({ detail }, { status: 403 })),
    );
    await expect(api.createTask({}, confirm)).rejects.toMatchObject({ status: 403 });
    expect(confirm).not.toHaveBeenCalled();
  },
);

it.each(["url", "file"])("keeps %s staged when consent for empty creation is declined", async (kind) => {
  const scopes = requireConsent();
  const user = userEvent.setup();
  mountApp(["/"]);
  const url = "https://github.com/pandas-dev/pandas/issues/1";
  if (kind === "url") {
    await user.click(screen.getByRole("button", { name: "导入 URL" }));
    await user.type(screen.getByRole("textbox", { name: /导入公开/ }), url);
    await user.click(screen.getByRole("button", { name: "导入" }));
  } else {
    await user.upload(screen.getByLabelText("上传附件"), new File(["id"], "sample.csv"));
    await user.click(screen.getByRole("button", { name: "发送" }));
  }
  await user.click(await screen.findByRole("button", { name: "取消并返回" }));
  await screen.findByText("已取消外发授权，未创建任务。");
  expect(creates).toEqual([{}]);
  expect(scopes).toEqual([null]);
  expect([...imports, ...uploads]).toEqual([]);
  expect(kind === "url" ? screen.getByDisplayValue(url) : screen.getByText("sample.csv")).toBeTruthy();
});

it("discards pending consent when the originating conversation unmounts", async () => {
  const scopes = requireConsent();
  const { client, view } = mountApp(["/"]);
  await userEvent.type(screen.getByLabelText("补充问题"), "取消{Enter}");
  await screen.findByText(consent.message);
  view.unmount();
  await waitFor(() => expect(client.isMutating()).toBe(0));
  expect(scopes).toEqual([null]);
});

it("reads the stored message and grant after denial without replaying the write", async () => {
  const read = vi.fn();
  server.use(
    http.post("*/api/tasks/t17/messages", async ({ request }) => {
      const body = await request.json() as Schema["MessageCreateRequest"];
      posts.push(body);
      messages.push(message("已保存的输入"));
      return HttpResponse.json({ detail: { code: "outbound_denied", message: "无法外发" } }, { status: 403 });
    }),
    http.get("*/api/tasks/t17/consent", () => {
      read();
      return HttpResponse.json<Schema["OutboundGrant"]>({
        state: "exhausted", scope: "original", notice: "仅测试", used: 2, limit: 2, at: task.created_at,
      });
    }),
  );
  mountApp(["/tasks/t17/chat"]);
  await ready();
  await userEvent.type(screen.getByLabelText("补充问题"), "再次澄清{Enter}");
  await screen.findByText("已保存的输入");
  await screen.findByText(/请求额度已耗尽/);
  expect(screen.queryByText("同意并创建任务")).toBeNull();
  expect(read).toHaveBeenCalledOnce();
  expect(posts).toEqual([{ text: "再次澄清" }]);
});

it("reads and refreshes the task grant without replaying a write or showing stale consent", async () => {
  let reads = 0;
  server.use(http.get("*/api/tasks/t17/consent", () => {
    reads++;
    if (reads === 3) return new HttpResponse(null, { status: 503 });
    return HttpResponse.json<Schema["OutboundGrant"]>({
      state: reads === 1 ? "active" : "exhausted", scope: "original",
      notice: "仅允许发送用于澄清的对话", used: reads, limit: 2, at: task.created_at,
    });
  }));
  mountApp(["/tasks/t17/chat"]);
  await ready();
  expect(reads).toBe(0);
  await userEvent.click(screen.getByRole("button", { name: "外发授权" }));
  await screen.findByText("授权范围有效");
  expect(screen.getByText("1 / 2")).toBeTruthy();
  await userEvent.click(screen.getByText("刷新记录"));
  await screen.findByText(/请求额度已耗尽/);
  await userEvent.click(screen.getByText("刷新记录"));
  await screen.findByText("未能读取授权记录。");
  expect(screen.queryByText(/请求额度已耗尽/)).toBeNull();
  expect(creates).toEqual([]);
});

it("sends the extended goal contract with explicit unknowns and zero limits intact", async () => {
  const change: Schema["GoalUpdateRequest"] = {
    expected_revision: task.revision,
    environment: [{ name: "pandas", value: null }],
    reproduction_steps: ["读取 CSV", null], constraints: [],
    acceptance_criteria: ["保留空值", "类型为 Int64"],
    research_mode: "specified", specified_solution: "显式指定 dtype",
    budget: { ...goal!.budget, max_tokens: 0, max_cost_usd_micros: 0 },
  };
  await api.updateGoal(task.id, change);
  expect(goalPatches).toEqual([change]);
});

it("edits all goal fields, restores evidence on reload and confirms only the new reference", async () => {
  server.use(...handlers);
  const user = userEvent.setup();
  const path = "/tasks/demo-2/chat";
  const { view } = mountApp([path]);
  await ready();
  const patch = vi.spyOn(api, "updateGoal");
  await user.click(screen.getByRole("button", { name: "编辑" }));
  await screen.findByText("保存草稿");
  const change = (label: string, value: string) =>
    fireEvent.change(screen.getByLabelText(label), { target: { value } });
  change("环境名称 2", "pandas");
  change("复现步骤 1", "先导入\n再运行");
  await user.click(screen.getByLabelText("添加复现步骤"));
  await user.click(screen.getByLabelText("添加约束条件"));
  change("约束条件 1", "仅离线");
  await user.click(screen.getByLabelText("独立设置验收条件"));
  change("验收条件 1", "保留缺失值");
  change("搜索轮次", "5");
  change("迭代次数", "3");
  change("执行时限（秒）", "7.009");
  change("沙箱 TTL（秒）", "25.003");
  change("Token 上限", "0");
  change("费用上限（美元）", "0");
  await user.click(screen.getByLabelText("验证指定方案"));
  const save = screen.getByRole("button", { name: "保存草稿" });
  await user.click(save);
  await screen.findByText("指定方案必须填写核心方法。");
  expect(patch).not.toHaveBeenCalled();
  change("核心方法", "指定 dtype");
  await user.click(save);
  await screen.findByText("v2 · 草稿");
  expect(patch).toHaveBeenCalledWith("demo-2", {
    expected_revision: 0, research_mode: "specified", specified_solution: "指定 dtype",
    environment: [expect.objectContaining({ name: "运行环境" }), { name: "pandas", value: null }],
    reproduction_steps: ["先导入\n再运行", null], constraints: ["仅离线"], acceptance_criteria: ["保留缺失值"],
    budget: { max_search_rounds: 5, max_iterations: 3, max_execution_ms: 7009,
      sandbox_ttl_ms: 25003, max_tokens: 0, max_cost_usd_micros: 0 },
  });
  view.unmount();
  mountApp([path]);
  await ready();
  expect(screen.getByText("独立验收条件")).toBeTruthy();
  expect(screen.getAllByText("未知")).toHaveLength(2);
  expect(screen.getAllByText(/来源：demo-2/).length).toBeGreaterThan(1);
  expect(screen.getByText(/指定核心方法 · 指定 dtype/)).toBeTruthy();
  await user.click(screen.getByRole("button", { name: "编辑" }));
  await user.click(screen.getByLabelText("自动研究"));
  change("预期行为", "保留空值");
  change("费用上限（美元）", "");
  await user.click(screen.getByText("保存草稿"));
  await screen.findByText("v3 · 草稿");
  const result = await api.goal("demo-2");
  expect(result.specified_solution).toBeNull();
  expect(result.budget.max_cost_usd_micros).toBeNull();
  expect(result.acceptance_criteria[0].value).toBe("保留缺失值");
  const confirm = vi.spyOn(api, "confirmGoal");
  await user.click(await ready());
  await screen.findByText(/目标 v3 已冻结/);
  expect(confirm).toHaveBeenCalledWith("demo-2", { expected_revision: 2, reviewed: goalReference(result) });
  expect(screen.queryByRole("button", { name: "编辑" })).toBeNull();
});

it("blocks stale edits and an unsent confirmation when another tab changes the version", async () => {
  const user = userEvent.setup();
  mountStandalone();
  await ready();
  await user.type(screen.getByLabelText("补充问题"), "确认目标");
  await user.click(screen.getByText("编辑"));
  await user.type(await screen.findByLabelText("目标"), "旧内容");
  goal = { ...goal!, version: 2, content_hash: "d".repeat(64) };
  task = { ...task, revision: 5 };
  Stream.instances[0].emit("goal.updated", 1);
  await screen.findByText(/请关闭编辑并重新审阅/);
  expect(screen.getByText("保存草稿").hasAttribute("disabled")).toBe(true);
  screen.getByText("取消编辑").focus();
  await user.keyboard("{Escape}");
  await ready();
  await user.click(screen.getByLabelText("发送"));
  await screen.findByText(/重新输入确认内容/);
  expect([...posts, ...goalPatches, ...confirmations]).toHaveLength(0);
});

it("refreshes a conflicting edit and omits the frozen budget and linked acceptance", async () => {
  const user = userEvent.setup();
  task.goal_version = goalReference(goal!);
  goal = { ...goal!, version: 2, content_hash: "b".repeat(64) };
  server.use(http.patch("*/api/tasks/t17/goal", async ({ request }) => {
    goalPatches.push(await request.json() as Schema["GoalUpdateRequest"]);
    goal = { ...goal!, version: 3, content_hash: "c".repeat(64) };
    task.revision++;
    return HttpResponse.json({ detail: { code: "stale_confirmation" } }, { status: 409 });
  }));
  mountStandalone();
  await ready();
  await user.click(screen.getByText("编辑"));
  await screen.findByText("保存草稿");
  expect(screen.queryByLabelText("Token 上限")).toBeNull();
  fireEvent.change(screen.getByLabelText("预期行为"), { target: { value: "新的预期" } });
  await user.click(screen.getByText("保存草稿"));
  await screen.findByText(/请关闭编辑并重新审阅/);
  expect(goalPatches).toEqual([{ expected_revision: 4, expected_behavior: "新的预期" }]);
  await user.keyboard("{Escape}");
  await screen.findByText("v3 · 草稿");
  expect(confirmations).toHaveLength(0);
});

it("confirms the displayed version through explicit conversation phrase", async () => {
  mountApp(["/tasks/t17/chat"]);
  await ready();
  const user = userEvent.setup();
  await user.type(
    screen.getByRole("textbox", { name: "补充问题" }),
    "确认目标",
  );
  await user.click(screen.getByRole("button", { name: "发送" }));
  await screen.findByText(/目标 v1 已冻结/);
  expect(posts).toEqual([
    {
      text: "确认目标",
      reviewed_goal: { reviewed: goalReference(goal!), expected_revision: 4 },
    },
  ]);
  expect(confirmations).toHaveLength(0);
  expect(
    screen.getByRole("link", { name: "查看研究阶段" }).getAttribute("href"),
  ).toBe("/tasks/t17/research");
});

it("button confirmation sends full reviewed version and revision", async () => {
  mountStandalone();
  const button = await ready();
  await userEvent.click(button);
  await screen.findByText(/目标 v1 已冻结/);
  expect(confirmations).toEqual([
    { reviewed: goalReference(goal!), expected_revision: 4 },
  ]);
});

it("refreshes a stale confirmation without automatically confirming the new version", async () => {
  server.use(
    http.post("*/api/tasks/t17/goal/confirm", async ({ request }) => {
      confirmations.push(
        (await request.json()) as Schema["ConfirmationRequest"],
      );
      goal = { ...goal!, version: 2, content_hash: "b".repeat(64) };
      task.revision = 5;
      return HttpResponse.json(
        { detail: { message: "stale_revision" } },
        { status: 409 },
      );
    }),
  );
  mountStandalone();
  await userEvent.click(await ready());
  await screen.findByText(/目标或任务状态已变化/);
  await screen.findByText("v2 · 草稿");
  expect(confirmations).toHaveLength(1);
  expect(confirmations[0].reviewed.version).toBe(1);
});

it("retains task, composer draft and URL popover after failed first import, then retries without creating again", async () => {
  server.use(
    http.post("*/api/tasks/t17/imports", () =>
      HttpResponse.json(
        { detail: { message: "外部站点暂不可用" } },
        { status: 502 },
      ),
    ),
  );
  mountApp(["/"]);
  const user = userEvent.setup();
  await user.type(
    screen.getByRole("textbox", { name: "补充问题" }),
    "保留未发送草稿",
  );
  await user.click(screen.getByRole("button", { name: "导入 URL" }));
  await user.type(
    screen.getByRole("textbox", { name: /导入公开 GitHub/ }),
    "https://github.com/pandas-dev/pandas/issues/1",
  );
  await user.click(screen.getByRole("button", { name: "导入" }));
  await screen.findByText("外部站点暂不可用");
  expect(screen.getByTestId("path").textContent).toBe("/tasks/t17/chat");
  expect(
    (screen.getByRole("textbox", { name: "补充问题" }) as HTMLTextAreaElement)
      .value,
  ).toBe("保留未发送草稿");
  server.resetHandlers();
  await user.click(screen.getByRole("button", { name: "导入" }));
  expect(
    await screen.findByText("<script>alert('source')</script>"),
  ).toBeTruthy();
  expect(document.querySelector("script")).toBeNull();
  expect(creates).toHaveLength(1);
  expect(imports).toEqual([
    { url: "https://github.com/pandas-dev/pandas/issues/1" },
  ]);
});

it("stages file in composer, uploads actual multipart file with text, and rejects oversized files", async () => {
  const fetch = globalThis.fetch;
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    if (typeof input === "string" && input.endsWith("/attachments")) {
      expect(init?.body).toBeInstanceOf(FormData);
      expect(init?.headers).toBeUndefined();
      const form = init!.body as FormData;
      const file = form.get("file") as File;
      const caption = form.get("text");
      uploads.push({
        name: file.name,
        text: typeof caption === "string" ? caption : null,
      });
      const result = {
        ...message(typeof caption === "string" && caption ? caption : file.name),
        attachments: [
          {
            artifact_id: "artifact1",
            filename: file.name,
            sha256: "a".repeat(64),
            size_bytes: file.size,
          },
        ],
      };
      messages.push(result);
      return new Response(JSON.stringify(result), {
        status: 201,
        headers: { "Content-Type": "application/json" },
      });
    }
    return fetch(input, init);
  });
  mountStandalone();
  await ready();
  const user = userEvent.setup();
  const file = new File(["id\n1\n"], "sample.csv", { type: "text/csv" });
  await user.upload(screen.getByLabelText("上传附件"), file);
  expect(screen.getByText("sample.csv")).toBeTruthy();
  await user.type(screen.getByRole("textbox", { name: "补充问题" }), "附带样本说明");
  await user.click(screen.getByRole("button", { name: "发送" }));
  expect(await screen.findByText("附带样本说明")).toBeTruthy();
  expect(uploads).toEqual([{ name: "sample.csv", text: "附带样本说明" }]);

  const large = new File(["x"], "large.csv");
  Object.defineProperty(large, "size", { value: 16 * 1024 * 1024 + 1 });
  await user.upload(screen.getByLabelText("上传附件"), large);
  expect(await screen.findByText("附件不能超过 16 MiB。")).toBeTruthy();
  expect(uploads).toHaveLength(1);
});

it("renders partial CREATED goal, supports inline edit via PATCH, and updates from SSE", async () => {
  task.status = "CREATED";
  task.waiting_reason = null;
  goal!.expected_behavior = { level: "unknown", value: null, source_refs: [] };
  mountStandalone();
  await screen.findAllByText("待澄清");
  expect(
    (
      screen.getByRole("button", {
        name: "确认目标并开始研究",
      }) as HTMLButtonElement
    ).disabled,
  ).toBe(true);

  const user = userEvent.setup();
  await user.type(
    screen.getByRole("textbox", { name: "补充问题" }),
    "还需要确认目标里的环境",
  );
  await user.click(screen.getByRole("button", { name: "发送" }));
  await waitFor(() => expect(posts).toHaveLength(1));
  expect(posts[0].reviewed_goal).toBeUndefined();

  await user.click(screen.getByRole("button", { name: "编辑" }));
  await user.type(await screen.findByLabelText("预期行为"), "保留 Int64");
  await user.click(screen.getByRole("button", { name: "保存草稿" }));
  await waitFor(() => expect(goalPatches).toHaveLength(1));
  expect(goalPatches[0]).toMatchObject({
    expected_behavior: "保留 Int64",
    expected_revision: 4,
  });

  task = {
    ...task,
    status: "WAITING_USER",
    waiting_reason: "confirm_goal",
    revision: 6,
  };
  Stream.instances[0].emit("goal.updated", 1);
  Stream.instances[0].emit("task.status_changed", 2);
  await ready();
  await screen.findByText("保留 Int64");
  expect(confirmations).toHaveLength(0);
});

it("isolates unsent confirmations and URLs across task navigation", async () => {
  const user = userEvent.setup();
  const other = { ...task, id: "t18", title: "另一项任务" };
  server.use(
    http.get("*/api/tasks/t18", () => HttpResponse.json(other)),
    http.get("*/api/tasks/t18/messages", () => HttpResponse.json([])),
    http.get("*/api/tasks/t18/goal", () =>
      HttpResponse.json(sampleGoal("t18", "other")),
    ),
  );
  mountApp(["/tasks/t17/chat", "/tasks/t18/chat"]);
  await ready();
  const original = Stream.instances[0];
  const delayed = original.onmessage!;
  await user.type(screen.getByLabelText("补充问题"), "确认目标");
  await user.click(screen.getByRole("button", { name: "导入 URL" }));
  await user.type(
    screen.getByLabelText(/导入公开 GitHub/),
    "https://github.com/a/b/issues/1",
  );
  await user.click(screen.getByText("后退"));
  await ready();
  expect(screen.getByTestId("path").textContent).toBe("/tasks/t17/chat");
  expect(original.close).toHaveBeenCalledOnce();
  expect(original.onmessage).toBeNull();
  delayed(new MessageEvent("message", { data: JSON.stringify({
    task_id: other.id, event_id: "late", type: "research.progress", seq: 19,
    timestamp: other.updated_at,
    payload: { stage: "research", kind: "source", job_id: "late-job", summary: "另一任务的来源" },
  }) }));
  expect((screen.getByLabelText("补充问题") as HTMLTextAreaElement).value).toBe(
    "",
  );
  expect(screen.queryByLabelText(/导入公开 GitHub/)).toBeNull();
  await user.click(screen.getByRole("button", { name: "发送" }));
  expect(posts).toHaveLength(0);
  await user.type(screen.getByLabelText("补充问题"), "仅属于 t17");
  await user.click(screen.getByText("前进"));
  await ready();
  expect(screen.queryByText("另一任务的来源")).toBeNull();
  expect((screen.getByLabelText("补充问题") as HTMLTextAreaElement).value).toBe(
    "",
  );
});

it("ignores a late create response after the user starts a new chat", async () => {
  const user = userEvent.setup();
  let finish!: (value: Schema["TaskDetail"]) => void;
  const pending = new Promise<Schema["TaskDetail"]>((resolve) => {
    finish = resolve;
  });
  const create = vi.spyOn(api, "createTask").mockReturnValueOnce(pending);
  const { client } = mountApp(["/"]);
  await user.type(screen.getByLabelText("补充问题"), "旧对话");
  await user.click(screen.getByRole("button", { name: "发送" }));
  await waitFor(() => expect(create).toHaveBeenCalledOnce());
  await user.click(screen.getAllByRole("button", { name: "新对话" })[0]);
  await user.type(screen.getByLabelText("补充问题"), "新对话的问题");
  await user.click(screen.getByRole("button", { name: "发送" }));
  await ready();
  finish({ ...task, id: "old" });
  await waitFor(() => expect(client.isMutating()).toBe(0));
  expect(client.getQueryData(["task", "old"])).toBeTruthy();
  expect(screen.getByTestId("path").textContent).toBe("/tasks/t17/chat");
  expect(await screen.findByText("新对话的问题")).toBeTruthy();
});

it("batches replay, filters unrelated events and resumes by task sequence", async () => {
  const user = userEvent.setup();
  const { client } = mountApp(["/", "/tasks/t17/chat"]);
  await ready();
  const invalidate = vi.spyOn(client, "invalidateQueries");
  const stream = Stream.instances[0];
  for (let seq = 1; seq <= 52; seq++) stream.emit("message.added", seq);
  stream.emit("log", 53);
  await waitFor(() => expect(invalidate).toHaveBeenCalledOnce());
  expect(invalidate).toHaveBeenCalledWith({ queryKey: ["messages", "t17"] });
  invalidate.mockClear();
  stream.emit("message.added", 52);
  stream.emit("task.status_changed", 57);
  await waitFor(() => expect(invalidate).toHaveBeenCalledTimes(3));
  expect(invalidate).not.toHaveBeenCalledWith({
    queryKey: ["messages", "t17"],
  });
  await user.click(screen.getByText("后退"));
  expect(stream.close).toHaveBeenCalledOnce();
  await user.click(screen.getByText("前进"));
  await ready();
  expect(Stream.instances.at(-1)?.url).toBe(
    "/api/tasks/t17/events/stream?after_seq=57",
  );
});

it.each(["/tasks/t17", "/tasks/t17/chat/"])(
  "opens unified chat from %s with compact 4-stage bar and collapsible goal card",
  async (path) => {
    const user = userEvent.setup();
    mountApp([path]);
    await ready();
    expect(screen.getByTestId("path").textContent).toMatch(
      /^\/tasks\/t17\/chat\/?$/,
    );
    expect(screen.queryByText("业务接口待接入")).toBeNull();
    expect(screen.getByRole("navigation", { name: "任务阶段" })).toBeTruthy();

    await user.click(screen.getByRole("button", { name: "收起目标卡片" }));
    expect(screen.queryByRole("complementary", { name: "目标卡片" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "查看目标卡片" }));
    expect(screen.getByRole("complementary", { name: "目标卡片" })).toBeTruthy();
  },
);

it("shares upload validation for dropped files and keeps frozen tasks read-only", async () => {
  const upload = vi
    .spyOn(api, "uploadAttachment")
    .mockResolvedValue(message("sample.csv"));
  mountStandalone();
  const confirm = await ready();
  const file = new File(["id\n1\n"], "sample.csv");
  const large = new File([], "large.csv");
  Object.defineProperty(large, "size", { value: 16 * 1024 * 1024 + 1 });
  const drop = (...files: File[]) =>
    fireEvent.drop(screen.getByLabelText("补充问题"), {
      dataTransfer: { files },
    });
  drop(file, file);
  expect(screen.getByText("请每次上传一个附件。")).toBeTruthy();
  drop(large);
  expect(screen.getByText("附件不能超过 16 MiB。")).toBeTruthy();
  expect(upload).not.toHaveBeenCalled();

  drop(file);
  expect(screen.getByText("sample.csv")).toBeTruthy();
  await userEvent.click(screen.getByRole("button", { name: "发送" }));
  await waitFor(() =>
    expect(upload).toHaveBeenCalledWith("t17", file, undefined),
  );
  await ready();
  await userEvent.click(confirm);
  await screen.findByText(/已冻结，研究已解锁/);
  expect(screen.queryByRole("textbox", { name: "补充问题" })).toBeNull();
  expect(upload).toHaveBeenCalledOnce();
});
