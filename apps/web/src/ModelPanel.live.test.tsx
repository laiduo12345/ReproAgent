// @vitest-environment jsdom
import { beforeAll, expect, it, vi } from "vitest";
import { fireEvent, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { mountResource } from "./mocks/resource-test";
import { ModelPanel } from "./ModelPanel";
import { installTestDialog } from "./mocks/dialog-test";

beforeAll(installTestDialog);

it("submits a replacement only to the local settings API and clears the secret after a failed save", async () => {
  const user = userEvent.setup();
  const secret = "synthetic-only-key";
  const fetch = vi.spyOn(globalThis, "fetch").mockImplementation(async (_, init) =>
    init?.method === "PUT"
      ? Response.json({ detail: { code: "credential_unavailable", message: "请检查凭据库" } }, { status: 503 })
      : Response.json({ revision: 1, provider: "openai-compatible", model: "demo",
        endpoint: "https://example.test/v1", masked_key: null }));
  const view = mountResource(<ModelPanel role="research" />);
  try {
    const input = await screen.findByLabelText<HTMLInputElement>("API Key");
    expect(input.placeholder).toContain("输入新密钥");
    expect(screen.getByText(/本机服务在保存时/)).toBeTruthy();
    fireEvent.change(input, { target: { value: secret } });
    await user.click(screen.getByText("保存配置"));
    expect(await screen.findByText("请检查凭据库")).toBeTruthy();
    const [[url, init]] = fetch.mock.calls.filter(([, init]) => init?.method === "PUT");
    expect(url).toBe("/api/settings/models/research");
    expect(JSON.parse(String(init?.body))).toMatchObject({ credential: "replace", api_key: secret });
    expect(input.value).toBe("");
    expect(JSON.stringify(view.client.getQueriesData({}))).not.toContain(secret);
    expect(JSON.stringify([localStorage, sessionStorage])).not.toContain(secret);
    expect(document.body.innerHTML).not.toContain(secret);
  } finally {
    view.unmount();
    fetch.mockRestore();
  }
});

it("binds a real-mode probe to the reviewed draft and clears its temporary credential on cancel and retry", async () => {
  const user = userEvent.setup();
  const secret = "probe-only-fixture";
  const fetch = vi.spyOn(globalThis, "fetch").mockImplementation(async (_, init) => {
    if (!init?.method) return Response.json({ revision: 1, provider: "openai-compatible", model: "demo",
      endpoint: "https://example.test/v1", masked_key: null });
    return new Headers(init.headers).get("X-ReproAgent-Consent") === "probe-scope"
      ? Response.json({ result: "provider_error" })
      : Response.json({ detail: {
        code: "outbound_consent_required", scope: "probe-scope", message: "仅向指定模型发送 ping",
      } }, { status: 403 });
  });
  const view = mountResource(<ModelPanel role="execution" />);
  try {
    const input = await screen.findByLabelText<HTMLInputElement>("API Key");
    const test = async () => {
      fireEvent.change(input, { target: { value: secret } });
      await user.click(screen.getByText("测试连接"));
      await screen.findByText("仅向指定模型发送 ping");
      expect(input.value).toBe("");
    };
    await test();
    await user.keyboard("{Escape}");
    await screen.findByText(/已取消连接测试/);
    expect(fetch.mock.calls.filter(([, init]) => init?.method)).toHaveLength(1);
    await test();
    await user.click(screen.getByText("同意并测试"));
    await screen.findByText(/模型服务未返回有效结果/);
    const writes = fetch.mock.calls.filter(([, init]) => init?.method);
    expect(writes.map(([url, init]) => [url, init?.method, new Headers(init?.headers).get("X-ReproAgent-Consent")]))
      .toEqual([null, null, "probe-scope"].map(scope => ["/api/settings/models/execution/test", "POST", scope]));
    expect(writes[1][1]?.body).toEqual(writes[2][1]?.body);
    expect(JSON.parse(String(writes[2][1]?.body))).toMatchObject({ api_key: secret, credential: "replace" });
    await user.click(screen.getByText("保存配置"));
    await screen.findByText(/重新输入后提交/);
    expect(fetch.mock.calls.some(([, init]) => init?.method === "PUT")).toBe(false);
    expect(JSON.stringify([localStorage, sessionStorage, view.client.getQueriesData({}),
      view.client.getMutationCache().getAll().map(m => m.state)])).not.toContain(secret);
  } finally {
    view.unmount();
    fetch.mockRestore();
  }
});
