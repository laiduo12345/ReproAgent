// @vitest-environment jsdom
import { beforeEach, expect, it, vi } from "vitest";
import { fireEvent, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http } from "msw";
import { api } from "./api/client";
import { normalizeEndpoint, settings, type ModelUpdate } from "./api/model-settings";
import { resetModels } from "./mocks/model-settings";
import { mountResource, useMockServer } from "./mocks/resource-test";
import { ConsentHistory } from "./OutboundConsent";
import { ModelPanel } from "./ModelPanel";

vi.mock("./api/client", async (original) => ({
  ...await original<typeof import("./api/client")>(), isMock: true,
}));

const server = useMockServer();
beforeEach(resetModels);
const role = "research";
const testUrl = "*/api/settings/models/research/test";
const form = async () => within(await screen.findByRole("group", { name: "研究模型" }));
const change = (input: HTMLElement, value: string) => fireEvent.change(input, { target: { value } });

it("simulates rotation without forwarding the key, and preserves the other role's draft", async () => {
  const user = userEvent.setup();
  const { client } = mountResource(<><ModelPanel role="research" /><ModelPanel role="execution" /></>);
  const research = await form();
  const execution = within(await screen.findByRole("group", { name: "执行模型" }));
  change(execution.getByLabelText("模型名称"), "keep-this-draft");
  const next = "https://new.example.test/v1";
  change(research.getByLabelText("服务端点"), next);
  await user.click(research.getByText("保存配置"));
  expect(research.getByRole("alert").textContent).toContain("新密钥");
  expect(research.getByPlaceholderText(/仅填演示值/)).toBeTruthy();
  expect(research.queryByText(/本机服务在保存时/)).toBeNull();
  const key = "private-fixture-never-sent";
  const capture = vi.spyOn(globalThis, "fetch");
  change(research.getByLabelText("API Key"), key);
  await user.click(research.getByText("保存配置"));
  await screen.findByText("配置已保存");
  const updated = await form();
  expect(await settings.model(role)).toMatchObject({ endpoint: next, masked_key: "••••••••" });
  expect(execution.getByDisplayValue("keep-this-draft")).toBeTruthy();
  expect((updated.getByLabelText("API Key") as HTMLInputElement).value).toBe("");
  expect(JSON.stringify(capture.mock.calls)).not.toContain(key);
  expect(JSON.stringify(client.getQueriesData({}))).not.toContain(key);
  expect(JSON.stringify(client.getMutationCache().getAll().map((m) => m.state))).not.toContain(key);
  expect(JSON.stringify([localStorage, sessionStorage])).not.toContain(key);
  await user.click(updated.getByLabelText("清除已保存的密钥"));
  await user.click(updated.getByText("保存配置"));
  await screen.findByLabelText("此端点不使用凭据");
  expect((await settings.model(role)).masked_key).toBeNull();
});

it("keeps a test separate from save, cancelling before the probe and binding approval to the draft", async () => {
  const user = userEvent.setup();
  const before = await settings.model(role);
  const probes: (string | null)[] = [];
  server.use(http.post(testUrl, ({ request }) => { probes.push(request.headers.get("X-ReproAgent-Consent")); }));
  mountResource(<ModelPanel role="research" />);
  const research = await form();
  change(research.getByLabelText("模型名称"), "probe-only");
  await user.click(research.getByText("测试连接"));
  await screen.findByText(/probe-only.*ping/);
  await user.keyboard("{Escape}");
  await screen.findByText(/已取消连接测试/);
  expect(probes).toEqual([null]);
  await user.click(research.getByText("测试连接"));
  await user.click(await screen.findByText("同意并测试"));
  await screen.findByText("模拟连接成功");
  expect(probes).toEqual([null, null, expect.stringMatching(/^demo-test-/)]);
  expect(await settings.model(role)).toEqual(before);
  change(research.getByLabelText("模型名称"), "another-model");
  expect(screen.queryByText("模拟连接成功")).toBeNull();
});

it.each([
  ["demo-auth", "auth_failed"], ["demo-missing", "model_not_found"],
  ["demo-timeout", "unreachable"], ["demo-expired", "login_expired"],
])("reports a distinct diagnostic for %s", async (model, result) => {
  const saved = await settings.model(role);
  const update: ModelUpdate = {
    expected_revision: saved.revision, provider: "codex", endpoint: "", model, credential: "clear",
  };
  const ask = vi.fn().mockResolvedValue(true);
  const response = await settings.test(role, update, ask, new AbortController().signal);
  expect(ask).toHaveBeenCalledTimes(1);
  expect(response.result).toBe(result);
});

it("rejects test replay and a changed draft, without accepting a task's grant", async () => {
  const saved = await settings.model(role);
  const draft = { expected_revision: saved.revision, provider: "codex", endpoint: "", model: "demo", credential: "clear" };
  const post = (scope?: string, model = "demo") => fetch("/api/settings/models/research/test", {
    method: "POST", headers: { "Content-Type": "application/json", ...(scope && { "X-ReproAgent-Consent": scope }) },
    body: JSON.stringify({ ...draft, model }),
  });
  const { detail } = await (await post()).json();
  const taskChallenge = await fetch("/api/tasks", {
    method: "POST", body: "{}", headers: { "Content-Type": "application/json" },
  });
  const task = await taskChallenge.json();
  expect(taskChallenge.status).toBe(403);
  expect((await post(task.detail.scope)).status).toBe(403);
  expect((await post(detail.scope, "other")).status).toBe(403);
  expect((await post(detail.scope)).status).toBe(200);
  expect((await post(detail.scope)).status).toBe(403);
});

it("aborts late test results on edit and discards the previous draft's outcome", async () => {
  const user = userEvent.setup();
  let finish!: (value: { result: "connected" }) => void;
  const pending = new Promise<{ result: "connected" }>((resolve) => { finish = resolve; });
  const spy = vi.spyOn(settings, "test").mockReturnValueOnce(pending);
  mountResource(<ModelPanel role="research" />);
  const research = await form();
  await user.selectOptions(research.getByLabelText("提供方"), "codex");
  await user.click(research.getByText("测试连接"));
  expect(spy).toHaveBeenCalledOnce();
  change(research.getByLabelText("模型名称"), "new-name");
  expect(spy.mock.calls[0][3].aborted).toBe(true);
  finish({ result: "connected" });
  await pending;
  expect(screen.queryByText("模拟连接成功")).toBeNull();
});

it("blocks old task writes after a destination change, and retrieves the original grant", async () => {
  const user = userEvent.setup();
  const task = await api.createTask({ prompt: "synthetic" }, async () => true);
  const saved = await settings.model("execution");
  await settings.saveModel("execution", {
    expected_revision: saved.revision, model: "changed", provider: "codex", endpoint: "", credential: "clear",
  });
  await expect(api.advanceDemo(task.id, "prepare_goal", 0)).rejects.toMatchObject({ status: 403 });
  await expect(api.importUrl(task.id, "https://github.com/org/repo/issues/1")).rejects.toMatchObject({ status: 403 });
  expect(await api.messages(task.id)).toHaveLength(1);
  mountResource(<ConsentHistory taskId={task.id} />);
  await user.click(screen.getByLabelText("外发授权"));
  await screen.findByText(/范围已变更/);
  expect(screen.getByText(/execution.example.test/)).toBeTruthy();
  await user.click(screen.getByText("刷新记录"));
  await screen.findByText(/范围已变更/);
  const ask = vi.fn().mockResolvedValue(false);
  await expect(api.createTask({}, ask)).rejects.toThrow("已取消");
  expect(ask).toHaveBeenCalledWith(expect.stringContaining("Codex CLI"));
});

it("reloads the winning revision on conflict without writing a second time", async () => {
  const user = userEvent.setup();
  mountResource(<ModelPanel role="research" />);
  const research = await form();
  const saved = await settings.model(role);
  await settings.saveModel(role, {
    expected_revision: saved.revision, model: "external", provider: "codex", endpoint: "", credential: "clear",
  });
  await user.selectOptions(research.getByLabelText("提供方"), "codex");
  change(research.getByLabelText("模型名称"), "stale");
  await user.click(research.getByText("保存配置"));
  await user.click(await research.findByText("重试"));
  await screen.findByDisplayValue("external");
  expect((await settings.model(role)).revision).toBe(saved.revision + 1);
});

it.each(["http://remote.test", "https://user:pass@host.test/v1", "https://endpoint.test/?key=abc", "broken"])(
  "rejects unsafe or malformed endpoint %s", (input) => expect(normalizeEndpoint(input)).toBeNull(),
);
