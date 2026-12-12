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
import { GoalConversation, RealHomeChat } from "./GoalConversation";
import { App } from "./App";
import { api } from "./api/client";
import { goalReference, type Schema } from "./api/contracts";
import { sampleGoal } from "./mocks/pandas";

let task: Schema["TaskDetail"];
let goal: Schema["GoalCardVersion"] | null;
let messages: Schema["TaskMessage"][];
let creates: unknown[];
let posts: Schema["MessageCreateRequest"][];
let confirmations: Schema["ConfirmationRequest"][];
let uploads: string[];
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
    this.onmessage?.(new MessageEvent("message", {
      data: JSON.stringify({ type, seq, task_id: task.id, event_id: `evt-${seq}` }),
    }));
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
  http.get("*/api/health", () => HttpResponse.json({ status: "ok" })),
  http.get("*/api/tasks", () => HttpResponse.json([task])),
  http.get("*/api/tasks/t17", () => HttpResponse.json(task)),
  http.get("*/api/tasks/t17/messages", () => HttpResponse.json(messages)),
  http.get("*/api/tasks/t17/goal", () =>
    goal ? HttpResponse.json(goal) : new HttpResponse(null, { status: 404 }),
  ),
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
    uploads.push(file.name);
    const result = {
      ...message(file.name),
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
  uploads = [];
  imports = [];
  Stream.instances = [];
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
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={entries}>
        <App />
        <Location />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return client;
}
function mount(home = false, entry = "/") {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  const result = render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[entry]}>
        {home ? (
          <RealHomeChat
            onResetSession={() => {}}
            onOpenManualCreate={() => {}}
          />
        ) : (
          <GoalConversation taskId="t17" />
        )}
        <Location />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return result;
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

it("creates once from home, persists task in URL, and restores messages and goal after refresh", async () => {
  const user = userEvent.setup();
  const view = mount(true);
  await user.type(
    screen.getByRole("textbox", { name: "补充问题" }),
    "实际：转换异常；预期：Int64",
  );
  await user.click(screen.getByRole("button", { name: "发送" }));
  await ready();
  expect(screen.getByTestId("location").textContent).toBe("?task=t17");
  expect(creates).toEqual([{ prompt: "实际：转换异常；预期：Int64" }]);
  expect(posts).toHaveLength(0);
  expect(Stream.instances[0].url).toBe(
    "/api/tasks/t17/events/stream?after_seq=0",
  );
  view.unmount();
  expect(Stream.instances[0].close).toHaveBeenCalledOnce();
  mount(true, "/?task=t17");
  await ready();
  expect(await screen.findByText("实际：转换异常；预期：Int64")).toBeTruthy();
  expect(creates).toHaveLength(1);
});

it("confirms the displayed version through either entry's explicit conversation phrase", async () => {
  mount(true, "/?task=t17");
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
  mount();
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
  mount();
  await userEvent.click(await ready());
  await screen.findByText(/目标或任务状态已变化/);
  await screen.findByText("v2 · 草稿");
  expect(confirmations).toHaveLength(1);
  expect(confirmations[0].reviewed.version).toBe(1);
});

it("retains task and composer after failed first import, then retries without creating again", async () => {
  server.use(
    http.post("*/api/tasks/t17/imports", () =>
      HttpResponse.json(
        { detail: { message: "外部站点暂不可用" } },
        { status: 502 },
      ),
    ),
  );
  mount(true);
  const user = userEvent.setup();
  await user.type(
    screen.getByRole("textbox", { name: "补充问题" }),
    "保留未发送草稿",
  );
  await user.click(screen.getByRole("button", { name: "导入 URL" }));
  await user.type(
    screen.getByRole("textbox", { name: /公开 GitHub/ }),
    "https://github.com/pandas-dev/pandas/issues/1",
  );
  await user.click(screen.getByRole("button", { name: "导入" }));
  await screen.findByText("外部站点暂不可用");
  expect(screen.getByTestId("location").textContent).toBe("?task=t17");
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

it("uploads actual multipart file metadata and rejects oversized files before sending", async () => {
  // jsdom File/FormData cannot be streamed by Node's fetch. Inspect the browser
  // boundary directly; the real multipart path is also checked in the browser.
  const fetch = globalThis.fetch;
  vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
    if (typeof input === "string" && input.endsWith("/attachments")) {
      expect(init?.body).toBeInstanceOf(FormData);
      expect(init?.headers).toBeUndefined();
      const file = (init!.body as FormData).get("file") as File;
      uploads.push(file.name);
      const result = {
        ...message(file.name),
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
  mount();
  await ready();
  const user = userEvent.setup();
  const file = new File(["id\n1\n"], "sample.csv", { type: "text/csv" });
  await user.upload(screen.getByLabelText("上传附件"), file);
  expect(await screen.findByText(/sample.csv · 5 字节/)).toBeTruthy();
  expect(uploads).toEqual(["sample.csv"]);
  const large = new File(["x"], "large.csv");
  Object.defineProperty(large, "size", { value: 20 * 1024 * 1024 + 1 });
  await user.upload(screen.getByLabelText("上传附件"), large);
  expect(await screen.findByText("附件不能超过 20 MiB。")).toBeTruthy();
  expect(uploads).toHaveLength(1);
});

it("renders partial CREATED goal and updates from SSE while leaving ordinary messages unconfirmed", async () => {
  task.status = "CREATED";
  task.waiting_reason = null;
  goal!.expected_behavior = { level: "unknown", value: null, source_refs: [] };
  mount();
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
  await waitFor(() =>
    expect(
      (screen.getByRole("button", { name: "发送" }) as HTMLButtonElement)
        .disabled,
    ).toBe(true),
  );
  goal = {
    ...goal!,
    version: 2,
    expected_behavior: {
      level: "confirmed",
      value: "保留 Int64",
      source_refs: ["msg-1"],
    },
  };
  task = {
    ...task,
    status: "WAITING_USER",
    waiting_reason: "confirm_goal",
    revision: 5,
  };
  Stream.instances[0].emit("goal.updated", 1);
  Stream.instances[0].emit("task.status_changed", 2);
  await ready();
  await screen.findByText("保留 Int64");
  expect(confirmations).toHaveLength(0);
});

it("isolates unsent confirmations and URLs across history navigation", async () => {
  const user = userEvent.setup();
  const other = { ...task, id: "t18", title: "另一项任务" };
  server.use(
    http.get("*/api/tasks/t18", () => HttpResponse.json(other)),
    http.get("*/api/tasks/t18/messages", () => HttpResponse.json([])),
    http.get("*/api/tasks/t18/goal", () => HttpResponse.json(sampleGoal("t18", "other"))),
  );
  mountApp(["/?task=t17", "/?task=t18"]);
  await ready();
  await user.type(screen.getByLabelText("补充问题"), "确认目标");
  await user.click(screen.getByRole("button", { name: "导入 URL" }));
  await user.type(screen.getByLabelText(/公开 GitHub/), "https://github.com/a/b/issues/1");
  await user.click(screen.getByText("后退"));
  await ready();
  expect(screen.getByTestId("location").textContent).toBe("?task=t17");
  expect((screen.getByLabelText("补充问题") as HTMLTextAreaElement).value).toBe("");
  expect(screen.queryByLabelText(/公开 GitHub/)).toBeNull();
  await user.click(screen.getByRole("button", { name: "发送" }));
  expect(posts).toHaveLength(0);
  await user.type(screen.getByLabelText("补充问题"), "仅属于 t17");
  await user.click(screen.getByText("前进"));
  await ready();
  expect((screen.getByLabelText("补充问题") as HTMLTextAreaElement).value).toBe("");
});

it("ignores a late create response after the user starts a new chat", async () => {
  const user = userEvent.setup();
  let finish!: (value: Schema["TaskDetail"]) => void;
  const pending = new Promise<Schema["TaskDetail"]>((resolve) => { finish = resolve; });
  const create = vi.spyOn(api, "createTask").mockReturnValueOnce(pending);
  const client = mountApp(["/"]);
  await user.type(screen.getByLabelText("补充问题"), "旧对话");
  await user.click(screen.getByRole("button", { name: "发送" }));
  await waitFor(() => expect(create).toHaveBeenCalledOnce());
  await user.click(screen.getByRole("button", { name: "新对话" }));
  await user.type(screen.getByLabelText("补充问题"), "新对话的问题");
  await user.click(screen.getByRole("button", { name: "发送" }));
  await ready();
  finish({ ...task, id: "old" });
  await waitFor(() => expect(client.isMutating()).toBe(0));
  expect(client.getQueryData(["task", "old"])).toBeTruthy();
  expect(screen.getByTestId("location").textContent).toBe("?task=t17");
  expect(await screen.findByText("新对话的问题")).toBeTruthy();
});

it("batches replay, filters unrelated events and resumes by task sequence", async () => {
  const user = userEvent.setup();
  const client = mountApp(["/", "/?task=t17"]);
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
  expect(invalidate).not.toHaveBeenCalledWith({ queryKey: ["messages", "t17"] });
  await user.click(screen.getByText("后退"));
  expect(stream.close).toHaveBeenCalledOnce();
  await user.click(screen.getByText("前进"));
  await ready();
  expect(Stream.instances.at(-1)?.url).toBe("/api/tasks/t17/events/stream?after_seq=57");
});

it.each(["/tasks/t17", "/tasks/t17/chat/"])("opens real chat from %s", async (path) => {
  mountApp([path]);
  await ready();
  expect(screen.getByTestId("path").textContent).toMatch(/^\/tasks\/t17\/chat\/?$/);
  expect(screen.queryByText("业务接口待接入")).toBeNull();
});

it("shares upload validation for dropped files and keeps frozen tasks read-only", async () => {
  const upload = vi.spyOn(api, "uploadAttachment").mockResolvedValue(message("sample.csv"));
  mount();
  const confirm = await ready();
  const file = new File(["id\n1\n"], "sample.csv");
  const large = new File([], "large.csv");
  Object.defineProperty(large, "size", { value: 20 * 1024 * 1024 + 1 });
  const drop = (...files: File[]) =>
    fireEvent.drop(screen.getByLabelText("补充问题"), { dataTransfer: { files } });
  drop(file, file);
  expect(screen.getByText("请每次上传一个附件。")).toBeTruthy();
  drop(large);
  expect(screen.getByText("附件不能超过 20 MiB。")).toBeTruthy();
  expect(upload).not.toHaveBeenCalled();
  drop(file);
  await waitFor(() => expect(upload).toHaveBeenCalledWith("t17", file));
  await ready();
  await userEvent.click(confirm);
  await screen.findByText(/已冻结，研究已解锁/);
  drop(file);
  expect(upload).toHaveBeenCalledOnce();
});
