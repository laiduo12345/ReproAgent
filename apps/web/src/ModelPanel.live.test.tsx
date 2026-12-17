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

it("sends one probe and keeps the typed key only in its field until the destination changes", async () => {
  const user = userEvent.setup();
  const secret = "probe-only-fixture";
  const fetch = vi.spyOn(globalThis, "fetch").mockImplementation(async (_, init) => {
    if (!init?.method) return Response.json({ revision: 1, provider: "openai-compatible", model: "demo",
      endpoint: "https://example.test/v1", masked_key: null });
    return Response.json({ result: "provider_error" });
  });
  const view = mountResource(<ModelPanel role="execution" />);
  try {
    const input = await screen.findByLabelText<HTMLInputElement>("API Key");
    fireEvent.change(input, { target: { value: secret } });
    await user.click(screen.getByText("测试连接"));
    await screen.findByText(/模型服务未返回有效结果/);
    expect(screen.queryByRole("dialog")).toBeNull();
    const writes = fetch.mock.calls.filter(([, init]) => init?.method);
    expect(writes).toHaveLength(1);
    const [[url, init]] = writes;
    expect(url).toBe("/api/settings/models/execution/test");
    expect(init?.method).toBe("POST");
    expect(JSON.parse(String(init?.body))).toMatchObject({ api_key: secret, credential: "replace" });
    expect(input.value).toBe(secret);
    fireEvent.change(screen.getByLabelText("服务端点"), { target: { value: "https://other.example.test/v1" } });
    expect(input.value).toBe("");
    expect(JSON.stringify([localStorage, sessionStorage, view.client.getQueriesData({}),
      view.client.getMutationCache().getAll().map(m => m.state)])).not.toContain(secret);
  } finally {
    view.unmount();
    fetch.mockRestore();
  }
});
