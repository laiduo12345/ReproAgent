// @vitest-environment jsdom
import { expect, it, vi } from "vitest";
import { fireEvent, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { mountResource } from "./mocks/resource-test";
import { ModelPanel } from "./ModelPanel";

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
