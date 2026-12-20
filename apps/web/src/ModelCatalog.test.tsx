// @vitest-environment jsdom
import { beforeAll, expect, it, vi } from "vitest";
import { screen, fireEvent } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ModelCatalog } from "./ModelCatalog";
import { mountResource } from "./mocks/resource-test";
import { installTestDialog } from "./mocks/dialog-test";

beforeAll(installTestDialog);

it("runs each explicit provider operation exactly once and saves referenced providers directly", async () => {
  const user = userEvent.setup();
  const provider = {
    id: "local", name: "本地网关", kind: "openai-compatible", endpoint: "http://127.0.0.1:8317/v1",
    enabled: true, models: [{ id: "m", upstream: "mini", enabled: true }], keys: [],
  };
  const fetch = vi.spyOn(globalThis, "fetch").mockImplementation(async (url, init) => {
    if (url === "/api/tasks") return Response.json([{ id:"a".repeat(32), title:"验证 CSV 读取", status:"EXECUTING" }]);
    if (init?.method === "POST") return Response.json({ result: "connected",
      models: String(url).endsWith("/discover") ? ["mini", "new-model"] : [] });
    const saved = init?.method === "PUT";
    return Response.json({
      catalog: { defaults: { research: "m" }, providers: [saved ? { ...provider, name: "新名称" } : provider],
        revision: saved ? 5 : 4 },
      references: { local: ["a".repeat(32), "b".repeat(32)] }, offline: false,
    });
  });
  const view = mountResource(<ModelCatalog />);
  try {
    const list = await screen.findByText("获取列表");
    expect(fetch).toHaveBeenCalledTimes(1);
    await user.click(list);
    expect(await screen.findByText("new-model")).toBeTruthy();
    expect(screen.getByRole("dialog").textContent).toContain("导入模型");
    expect(screen.queryByText("连接测试外发授权")).toBeNull();
    await user.keyboard("{Escape}");
    await user.click(screen.getByText("测试连接"));
    expect((await screen.findByRole("status")).textContent).toBe("连接成功");
    expect(screen.queryByRole("dialog")).toBeNull();
    fireEvent.change(screen.getByLabelText("供应商名称"), { target: { value: "新名称" } });
    await user.click(screen.getByText("保存供应商"));
    await screen.findByText("供应商已保存。");
    const writes = fetch.mock.calls.filter(([, init]) => init?.method !== "GET");
    expect(writes.map(([url, init]) => [url, init?.method, new Headers(init?.headers).has("X-ReproAgent-Consent")]))
      .toEqual([
        ["/api/settings/providers/local/discover", "POST", false],
        ["/api/settings/providers/local/test", "POST", false],
        ["/api/settings/providers/local", "PUT", false],
      ]);
    expect(JSON.parse(String(writes[0][1]?.body))).toEqual({ expected_revision: 4, role: "research" });
    expect(JSON.parse(String(writes[1][1]?.body))).toMatchObject({ expected_revision: 4, model_id: "m" });
    await user.click(screen.getByText("删除供应商"));
    expect(screen.getByText("确认删除")).toBeTruthy();
    const task = await screen.findByRole("link", { name: "验证 CSV 读取" });
    expect(task.getAttribute("href")).toBe("/tasks/" + "a".repeat(32) + "/execution");
    expect(screen.getByText("活动任务 2")).toBeTruthy();
    expect(screen.getByRole("dialog").textContent).not.toMatch(/a{32}|b{32}/);
    expect(fetch.mock.calls.some(([, init]) => init?.method === "DELETE")).toBe(false);
  } finally {
    view.unmount();
    fetch.mockRestore();
  }
});

it("round-trips exact per-million dollar rates and rejects unsupported precision", async () => {
  const user = userEvent.setup();
  const model = { id: "m", upstream: "mini", enabled: true, rate: 100, host_rate: false };
  let provider = { id: "local", name: "本地", kind: "openai-compatible", endpoint: "https://example.test/v1", enabled: true, models: [model], keys: [] };
  let revision = 1;
  const fetch = vi.spyOn(globalThis, "fetch").mockImplementation(async (_, init) => {
    if (init?.method === "PUT") {
      provider = JSON.parse(String(init.body)).provider;
      revision++;
    }
    return Response.json({ catalog: { defaults: {}, providers: [provider], revision }, references: {}, offline: true });
  });
  const view = mountResource(<ModelCatalog />);
  try {
    const expand = () => screen.findByRole("button", { name: "mini" }).then(button => user.click(button));
    const input = () => screen.getByLabelText<HTMLInputElement>(/估算费率/);
    await expand();
    expect(input().value).toBe("0.1");
    fireEvent.change(input(), { target: { value: "0.0001" } });
    await user.click(screen.getByText("保存供应商"));
    expect(await screen.findByText(/最多三位小数/)).toBeTruthy();
    expect(revision).toBe(1);
    for (const [draft, saved] of [["1.001", 1001], ["0", 0], ["", null]] as const) {
      fireEvent.change(input(), { target: { value: draft } });
      await user.click(screen.getByText("保存供应商"));
      await expand();
      expect(provider.models[0]).toMatchObject({ rate: saved, host_rate: false });
      expect(input().value).toBe(draft);
    }
  } finally {
    view.unmount();
    fetch.mockRestore();
  }
});

it("warns before key entry without blocking anonymous API connections on a machine with no credential store", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockImplementation(async () => Response.json({
    catalog: { defaults: {}, providers: [], revision: 1 }, references: {}, credential_store: null,
    credential_issue: "请启用 Secret Service。", offline: true,
  }));
  const view = mountResource(<ModelCatalog />);
  try {
    await userEvent.click(await screen.findByText("新建连接"));
    expect(screen.getByRole("alert").textContent).toContain("Secret Service");
    expect(screen.getByText(/离线模式/)).toBeTruthy();
    expect(screen.getByText<HTMLButtonElement>("添加密钥").disabled).toBe(true);
    expect(screen.queryByLabelText("连接方式")).toBeNull();
    fireEvent.change(screen.getByLabelText("供应商名称"), { target: { value: "匿名网关" } });
    expect(screen.getByText<HTMLButtonElement>("保存供应商").disabled).toBe(true);
    fireEvent.change(screen.getByLabelText("Base URL"), { target: { value: "http://127.0.0.1:9000/v1" } });
    expect(screen.getByText<HTMLButtonElement>("保存供应商").disabled).toBe(false);
    expect(screen.getByText<HTMLButtonElement>("获取列表").disabled).toBe(true);
  } finally {
    view.unmount();
    fetch.mockRestore();
  }
});

it("keeps key replacements out of caches and clears the field even after a rejected save", async () => {
  const secret = "catalog-private-fixture";
  const fetch = vi.spyOn(globalThis, "fetch").mockImplementation(async (_, init) =>
    init?.method === "PUT" ? Response.json({ detail: { code: "credential_write_failed", message: "写入系统凭据库失败" } }, { status: 503 })
      : Response.json({ catalog: { defaults: {}, providers: [], revision: 1 }, references: {} }));
  const view = mountResource(<ModelCatalog />);
  try {
    await userEvent.click(await screen.findByText("新建连接"));
    fireEvent.change(screen.getByLabelText("供应商名称"), { target: { value: "test" } });
    fireEvent.change(screen.getByLabelText("Base URL"), { target: { value: "https://example.test/v1" } });
    await userEvent.click(screen.getByText("添加密钥"));
    const input = screen.getByLabelText<HTMLInputElement>("API Key 1");
    fireEvent.change(input, { target: { value: secret } });
    await userEvent.click(screen.getByText("保存供应商"));
    expect(await screen.findByText("写入系统凭据库失败")).toBeTruthy();
    expect(input.value).toBe("");
    expect(fetch.mock.calls.map(([url]) => String(url))).toHaveLength(2);
    expect(JSON.stringify(view.client.getQueriesData({}))).not.toContain(secret);
    expect(JSON.stringify([localStorage, sessionStorage])).not.toContain(secret);
    expect(document.body.innerHTML).not.toContain(secret);
  } finally {
    view.unmount();
    fetch.mockRestore();
  }
});
