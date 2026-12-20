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

class Stream extends EventTarget {
  static instances: Stream[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((event: MessageEvent) => void) | null = null;
  onerror: (() => void) | null = null;
  close = vi.fn();
  constructor(public url: string) {
    super();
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

it("uses a compact conversation title before the first goal is ready", async () => {
  task = { ...task, status: "CREATED", title: task.id, waiting_reason: null };
  goal = null;
  mountApp(["/tasks/t17/chat"]);
  const title = await screen.findByRole("heading", { name: "新对话" });
  expect(title.getAttribute("title")).toBe("新对话");
});

it("names a cloned task by its source and keeps the exact report link", async () => {
  const source = { ...task, id: "source-id", title: "原始实验" };
  task = { ...task, origin: {
    task_id: source.id, source_run_id: "private-run", copied_inputs: ["input.csv"], skipped_inputs: [],
    goal_version: { object_id: "goal", content_hash: "b".repeat(64), version: 2 }, package_version: null,
  } };
  server.use(http.get("*/api/tasks", () => HttpResponse.json([task, source])));
  mountApp(["/tasks/t17/chat"]);
  const link = await screen.findByRole("link", { name: /原始实验.*目标 v2.*查看原始运行/ });
  expect(link.getAttribute("href")).toBe("/tasks/source-id/report?run=private-run");
  expect(screen.queryByText(/private-run|source-id|本地 API 已连接/)).toBeNull();
});

it("shows the opening message on the chat route before the receipt and carries the next draft", async () => {
  let finish!: (value: Schema["TaskDetail"]) => void;
  const receipt = new Promise<Schema["TaskDetail"]>(resolve => { finish = resolve; });
  vi.spyOn(api, "createTask").mockReturnValueOnce(receipt);
  const user = userEvent.setup();
  mountApp(["/"]);
  await user.type(screen.getByLabelText("补充问题"), "首次发送{Enter}");
  await waitFor(() => expect(screen.getByTestId("path").textContent).toMatch(/^\/tasks\/[a-f0-9]{32}\/chat$/));
  expect(screen.getAllByText("首次发送")).toHaveLength(1);
  expect(screen.getAllByRole("button", { name: "取消提交" })).toHaveLength(1);
  expect(screen.queryByText("今天要排查什么故障？")).toBeNull();
  await user.type(screen.getByLabelText("补充问题"), "草稿");
  const saved = message("首次发送");
  messages = [saved];
  finish({ ...task, initial_message: saved });
  await ready();
  expect(screen.getAllByText("首次发送")).toHaveLength(1);
  expect((screen.getByLabelText("补充问题") as HTMLTextAreaElement).value).toBe("草稿");
});

it("aborts an unsaved submission and restores the text without leaving a phantom message", async () => {
  const user = userEvent.setup();
  const { client } = mountApp(["/tasks/t17/chat"]);
  await ready();
  const request = vi.spyOn(api, "addMessage").mockImplementationOnce((_id, _body, submission) =>
    new Promise((_, reject) => {
      submission!.signal.addEventListener("abort", () => reject(new Error("已取消提交")));
    }));
  await user.type(screen.getByLabelText("补充问题"), "未保存{Enter}");
  await user.click(await screen.findByRole("button", { name: "取消提交" }));
  expect(request.mock.calls[0][2]?.signal.aborted).toBe(true);
  await waitFor(() => expect((screen.getByLabelText("补充问题") as HTMLTextAreaElement).value).toBe("未保存"));
  expect(client.getQueryData<Schema["TaskMessage"][]>(["messages", "t17"])?.some(
    row => row.text === "未保存")).toBe(false);
});

it("keeps a single optimistic message through an old GET and replaces its temporary id on acknowledgement", async () => {
  let finish!: (value: Schema["TaskMessage"]) => void;
  const response = new Promise<Schema["TaskMessage"]>(resolve => { finish = resolve; });
  vi.spyOn(api, "addMessage").mockReturnValueOnce(response);
  const { client } = mountApp(["/tasks/t17/chat"]);
  await ready();
  const user = userEvent.setup();
  await user.type(screen.getByLabelText("补充问题"), "新的信息{Enter}");
  expect(screen.getAllByText("新的信息")).toHaveLength(1);
  await client.refetchQueries({ queryKey: ["messages", "t17"] });
  expect(screen.getAllByText("新的信息")).toHaveLength(1);
  const saved = message("新的信息");
  messages.push(saved);
  finish(saved);
  await waitFor(() => expect(document.getElementById("message-" + saved.message_id)).toBeTruthy());
  expect(screen.getAllByText("新的信息")).toHaveLength(1);
});

it("streams isolated chunks, blocks confirmation and stops the precise turn without losing a draft", async () => {
  const user = userEvent.setup();
  const { client } = mountApp(["/tasks/t17/chat"]);
  await ready();
  await waitFor(() => expect(Stream.instances.length).toBeGreaterThan(0));
  const stream = Stream.instances.at(-1)!;
  const invalidate = vi.spyOn(client, "invalidateQueries");
  stream.onopen?.();
  expect(invalidate).not.toHaveBeenCalled();
  const send = (kind: string, seq: number, value = "", turn_id = "start") =>
    stream.dispatchEvent(new MessageEvent("clarification", { data: JSON.stringify({
      kind, seq, value, task_id: "t17", turn_id, revision: 4, reply_id: "answer",
      stage: "正在提取事实", reasoning: "", text: "",
    }) }));
  send("snapshot", 0);
  send("reasoning", 1, "核对版本");
  send("text", 2, "正在");
  send("text", 2, "重复");
  send("text", 3, "排查");
  send("text", 4, "旧轮", "old");
  await screen.findByText("正在排查");
  const summary = screen.getByRole("region", { name: "思考摘要内容" });
  expect(summary.textContent).toBe("核对版本");
  const toggle = screen.getByRole("button", { name: "思考摘要", expanded: true });
  await user.click(toggle);
  expect(screen.queryByRole("region", { name: "思考摘要内容" })).toBeNull();
  send("reasoning", 4, "和环境");
  await user.click(toggle);
  expect(summary.textContent).toBe("核对版本和环境");
  expect((screen.getByRole("button", { name: "确认目标并开始研究" }) as HTMLButtonElement).disabled).toBe(true);
  const stop = vi.spyOn(api, "stopClarification").mockResolvedValue({status: "stopped"});
  await user.type(screen.getByLabelText("补充问题"), "草稿");
  await user.click(screen.getByRole("button", { name: "停止生成" }));
  await waitFor(() => expect(stop).toHaveBeenCalledWith("t17", "start"));
  expect((screen.getByLabelText("补充问题") as HTMLTextAreaElement).value).toBe("草稿");
});

it("retries a saved failed reply once without duplicating the input or clearing the draft", async () => {
  const user = userEvent.setup();
  const failed: Schema["TaskMessage"] = {
    ...message("连接失败"), role: "assistant", generation_status: "failed",
    generation_steps: ["正在整理输入", "正在等待模型响应", "正在重试（5/5）"],
  };
  messages.push(failed);
  const retry = vi.spyOn(api, "retryClarification").mockImplementation(async () => {
    messages = [...messages, { ...message("已成功重试"), role: "assistant", retry_of: failed.message_id }];
    return task;
  });
  mountApp(["/tasks/t17/chat"]);
  await ready();
  expect((await screen.findByRole("region", { name: "处理进度内容" })).textContent).toContain("重试（5/5）");
  const box = screen.getByLabelText("补充问题") as HTMLTextAreaElement;
  await user.type(box, "尚未发送的草稿");
  await user.click(screen.getByRole("button", { name: "重试" }));
  await screen.findByText("已成功重试");
  expect(retry).toHaveBeenCalledWith("t17", failed.message_id);
  expect(retry).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("button", { name: "重试" })).toBeNull();
  expect(box.value).toBe("尚未发送的草稿");
  expect(posts).toHaveLength(0);
});

it("displays retry delay and accepts replacement snapshots without concatenating partial replies", async () => {
  mountApp(["/tasks/t17/chat"]);
  await ready();
  await waitFor(() => expect(Stream.instances.length).toBeGreaterThan(0));
  const stream = Stream.instances.at(-1)!;
  const send = (part: object) => stream.dispatchEvent(new MessageEvent("clarification", {
    data: JSON.stringify({ task_id: "t17", turn_id: "msg-0", reply_id: "answer", revision: 4, ...part }),
  }));
  send({ kind: "snapshot", seq: 0, stage: "正在回复", reasoning: "摘要", text: "中断前的文字" });
  send({ kind: "stage", seq: 1, value: "连接中断，1 秒后重试（1/5）" });
  await screen.findByText("连接中断，1 秒后重试（1/5）");
  expect(screen.getByText("中断前的文字")).toBeTruthy();
  expect(screen.getByRole("button", { name: "停止生成" })).toBeTruthy();
  send({ kind: "snapshot", seq: 2, stage: "正在回复", reasoning: "新的摘要", text: "完整的新回复" });
  await screen.findByText("完整的新回复");
  expect(screen.queryByText("中断前的文字")).toBeNull();
  expect(screen.getByRole("region", { name: "思考摘要内容" }).textContent).toBe("新的摘要");
});

it("follows new summary lines until the reader scrolls back and preserves their position on completion", async () => {
  const user = userEvent.setup();
  mountApp(["/tasks/t17/chat"]);
  await ready();
  await waitFor(() => expect(Stream.instances.length).toBeGreaterThan(0));
  const stream = Stream.instances.at(-1)!;
  const send = (part: object) => stream.dispatchEvent(new MessageEvent("clarification", {
    data: JSON.stringify({ task_id: "t17", turn_id: "msg-0", reply_id: "answer", revision: 4, ...part }),
  }));
  send({ kind: "snapshot", seq: 0, stage: "正在整理输入", reasoning: "", text: "" });
  expect(await screen.findByText("正在整理输入")).toBeTruthy();
  expect(screen.queryByRole("region", { name: "思考摘要内容" })).toBeNull();

  send({ kind: "reasoning", seq: 1, value: "核对" });
  const viewport = await screen.findByRole("region", { name: "思考摘要内容" });
  // jsdom has no layout. Emulate a three-line viewport and a clamped scroll offset.
  let top = 0;
  let height = 120;
  Object.defineProperties(viewport, {
    clientHeight: { value: 60 },
    scrollHeight: { get: () => height },
    scrollTop: { get: () => top, set: (v: number) => { top = Math.min(v, height - 60); } },
  });
  send({ kind: "reasoning", seq: 2, value: "版本" });
  await waitFor(() => expect(top).toBe(60));
  fireEvent.scroll(viewport, { target: { scrollTop: 10 } });
  height = 180;
  send({ kind: "reasoning", seq: 3, value: "完成" });
  await screen.findByText("核对版本完成");
  expect(top).toBe(10);
  await user.click(screen.getByRole("button", { name: "回到最新" }));
  expect(top).toBe(120);
  fireEvent.scroll(viewport, { target: { scrollTop: 30 } });
  send({ kind: "end", seq: 4, status: "completed",
    reply: { ...message("完整回复"), message_id: "answer", role: "assistant" } });
  await screen.findByText("完整回复");
  expect(screen.getByRole("region", { name: "思考摘要内容" })).toBe(viewport);
  expect(top).toBe(30);
  expect(screen.getByRole("button", { name: "回到底部" })).toBeTruthy();
});

it("switches home examples with their files, preserving user files without sending", async () => {
  const stage = vi.spyOn(api, "stageFile");
  mountApp(["/"]);
  const input = screen.getByLabelText<HTMLTextAreaElement>("补充问题");
  await userEvent.upload(screen.getByLabelText("上传附件"), new File(["info"], "log.txt"));
  for (const [tag, symptom, ...names] of [
    ["数据处理", "id 留空", "sample.csv"],
    ["配置排错", "9100", ".env", "config.yaml"],
    ["编码异常", "找不到 id", "orders.csv"],
    ["依赖冲突", "cv2 导入失败", "requirements.txt"],
    ["依赖冲突", "cv2 导入失败", "requirements.txt"],
  ]) {
    await userEvent.click(screen.getByRole("button", { name: new RegExp(tag) }));
    expect(input.value).toContain(symptom);
    expect(screen.getAllByLabelText("移除待发送附件")).toHaveLength(names.length + 2);
    for (const name of ["log.txt", "reproduce.py", ...names]) expect(screen.getByText(name)).toBeTruthy();
    expect(input.value).not.toMatch(/^(目标|实际|预期|限制)：/m);
  }
  expect(input.value).toContain("这两个版本最好都不要动");
  expect(input.value).toContain("尽量用最小的改动");
  await userEvent.click(screen.getAllByLabelText("移除待发送附件").at(-1)!);
  expect(screen.queryByText("requirements.txt")).toBeNull();
  expect(stage).not.toHaveBeenCalled();
  expect(creates).toHaveLength(0);
  expect(confirmations).toHaveLength(0);
});

it("leaves the draft intact if an example would overwrite a user's attachment", async () => {
  mountApp(["/"]);
  const input = screen.getByLabelText<HTMLTextAreaElement>("补充问题");
  await userEvent.type(input, "我的程序");
  await userEvent.upload(screen.getByLabelText("上传附件"), new File(["original"], "reproduce.py"));
  await userEvent.click(screen.getByRole("button", { name: /依赖冲突/ }));
  expect(input.value).toBe("我的程序");
  expect(screen.getByText("附件重名，请修改文件名后添加。")).toBeTruthy();
  expect(screen.getAllByLabelText("移除待发送附件")).toHaveLength(1);
  expect(screen.queryByText("requirements.txt")).toBeNull();
});

it("batches the selected example files with the edited prompt only on send", async () => {
  const user = userEvent.setup();
  const stage = vi.spyOn(api, "stageFile").mockImplementation(async (_, file) => ({upload_id: file.name}));
  mountApp(["/"]);
  await user.click(screen.getByRole("button", { name: /配置排错/ }));
  await user.click(screen.getByRole("button", { name: /依赖冲突/ }));
  const input = screen.getByLabelText<HTMLTextAreaElement>("补充问题");
  fireEvent.change(input, {target: {value: input.value + " 附件见下。"}});
  const prompt = input.value;
  expect(stage).not.toHaveBeenCalled();
  await user.click(screen.getByRole("button", {name: "发送"}));
  await ready();
  expect(creates).toHaveLength(1);
  expect(creates[0]).not.toHaveProperty("prompt");
  expect(stage.mock.calls.map(([, file]) => file.name)).toEqual(["reproduce.py", "requirements.txt"]);
  expect(posts).toEqual([{text: prompt, attachment_ids: ["reproduce.py", "requirements.txt"]}]);
  expect(confirmations).toHaveLength(0);
});

it("creates once from home via Enter key, seamlessly navigates to /tasks/:id/chat, and restores on reload", async () => {
  const user = userEvent.setup();
  const { view } = mountApp(["/"]);
  const textbox = screen.getByRole("textbox", { name: "补充问题" });
  await user.type(textbox, "实际：转换异常；预期：Int64{Enter}");
  await ready();
  expect(screen.getByTestId("path").textContent).toBe("/tasks/t17/chat");
  expect(creates).toEqual([{ prompt: "实际：转换异常；预期：Int64", expected_model_fingerprints: {
    research: expect.stringContaining("demo-research"), execution: expect.stringContaining("demo-execution"),
  } }]);
  expect(posts).toHaveLength(0);
  expect(Stream.instances[0].url).toBe(
    "/api/tasks/t17/events/stream?after_seq=0&clarifications=true",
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
  expect(creates).toEqual([{ prompt: "待发送的内容", model_selection: { research: "demo-coder" },
    expected_model_fingerprints: {
      research: expect.stringContaining("demo-coder"), execution: expect.stringContaining("demo-execution"),
    },
  }]);
  expect(screen.queryByRole("dialog")).toBeNull();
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

function rejectCreation() {
  server.use(
    http.post("*/api/tasks", async ({ request }) => {
      creates.push(await request.json());
      return HttpResponse.json({ detail: {
        code: "model_revision_conflict", message: "模型配置已变更，请重新选择模型后发送。",
      } }, { status: 409 });
    }),
  );
}

it("keeps the draft on a changed destination without replaying the first send", async () => {
  rejectCreation();
  mountApp(["/"]);
  const input = screen.getByLabelText<HTMLTextAreaElement>("补充问题");
  await userEvent.type(input, "修复类型{Enter}");
  await screen.findByText("模型配置已变更，请重新选择模型后发送。");
  expect(creates).toHaveLength(1);
  expect(input.value).toBe("修复类型");
  expect(screen.queryByRole("dialog")).toBeNull();
});

it("submits a manual task directly without opening another dialog", async () => {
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
  await ready();
  expect(creates).toHaveLength(1);
  expect(creates[0]).toMatchObject({ prompt: expect.stringContaining("修复类型") });
  expect(screen.queryByRole("dialog")).toBeNull();
  expect(screen.getByTestId("path").textContent).toBe("/tasks/t17/chat");
});

it("does not retry or pop up a consent challenge from an older API", async () => {
  const send = vi.fn();
  server.use(http.post("*/api/tasks", () => {
    send();
    return HttpResponse.json({ detail: {
      code: "outbound_consent_required", message: "旧版 API", scope: "old",
    } }, { status: 403 });
  }));
  await expect(api.createTask({})).rejects.toMatchObject({ status: 403 });
  expect(send).toHaveBeenCalledOnce();
});

it.each(["url", "file"])("keeps %s staged when task creation fails", async (kind) => {
  rejectCreation();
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
  await screen.findByText("模型配置已变更，请重新选择模型后发送。");
  expect(creates).toHaveLength(1);
  expect(creates[0]).not.toHaveProperty("prompt");
  expect(screen.queryByRole("dialog")).toBeNull();
  expect([...imports, ...uploads]).toEqual([]);
  expect(kind === "url" ? screen.getByDisplayValue(url) : screen.getByText("sample.csv")).toBeTruthy();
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
  await userEvent.click(screen.getByRole("button", { name: "任务管理" }));
  await userEvent.click(screen.getByRole("menuitem", { name: "外发记录" }));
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
  change("沙箱保留时长（秒）", "25.003");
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
      sandbox_ttl_ms: 25003, max_record_bytes: 2 ** 30, max_tokens: 0, max_cost_usd_micros: 0 },
  });
  view.unmount();
  mountApp([path]);
  await ready();
  expect(screen.getByText("独立验收条件")).toBeTruthy();
  expect(screen.getAllByText("未知")).toHaveLength(2);
  expect(screen.queryByText(/^来源：/)).toBeNull();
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

it("requires an inline review before confirming a natural language request", async () => {
  mountApp(["/tasks/t17/chat"]);
  await ready();
  const user = userEvent.setup();
  await user.type(
    screen.getByRole("textbox", { name: "补充问题" }),
    "没问题，就这样查",
  );
  await user.click(screen.getByRole("button", { name: "发送" }));
  expect(posts).toHaveLength(0);
  expect(confirmations).toHaveLength(0);
  await user.click(await screen.findByRole("button", { name: "确认并启动研究" }));
  await screen.findByText(/目标 v1 已冻结/);
  expect(confirmations).toEqual([{ reviewed: goalReference(goal!), expected_revision: 4 }]);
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
  await waitFor(() => expect(screen.getByTestId("path").textContent).toBe("/tasks/t17/chat"));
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
      expect(new Headers(init?.headers).has("content-type")).toBe(false);
      expect(new Headers(init?.headers).get("X-Submission-ID")).toMatch(/^[0-9a-f]{32}$/);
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
  Object.defineProperty(large, "size", { value: 64 * 1024 * 1024 + 1 });
  await user.upload(screen.getByLabelText("上传附件"), large);
  expect(await screen.findByText("附件不能超过 64 MiB。")).toBeTruthy();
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
    "/api/tasks/t17/events/stream?after_seq=57&clarifications=true",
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
  Object.defineProperty(large, "size", { value: 64 * 1024 * 1024 + 1 });
  const drop = (...files: File[]) =>
    fireEvent.drop(screen.getByLabelText("补充问题"), {
      dataTransfer: { files },
    });
  drop(file, file);
  expect(screen.getByText("附件重名，请修改文件名后添加。")).toBeTruthy();
  drop(large);
  expect(screen.getByText("附件不能超过 64 MiB。")).toBeTruthy();
  expect(upload).not.toHaveBeenCalled();

  drop(file);
  expect(screen.getByText("sample.csv")).toBeTruthy();
  await userEvent.click(screen.getByRole("button", { name: "发送" }));
  await waitFor(() =>
    expect(upload).toHaveBeenCalledWith("t17", file, undefined, expect.objectContaining({ id: expect.any(String) })),
  );
  await ready();
  await userEvent.click(confirm);
  await screen.findByText(/已冻结，研究已解锁/);
  expect(screen.queryByRole("textbox", { name: "补充问题" })).toBeNull();
  expect(upload).toHaveBeenCalledOnce();
});
