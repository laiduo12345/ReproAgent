// @vitest-environment jsdom
import { expect, it, vi } from "vitest";
import { screen, fireEvent } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { ModelCatalog } from "./ModelCatalog";
import { mountResource } from "./mocks/resource-test";

it("keeps key replacements out of caches and clears the field even after a rejected save", async () => {
  const secret = "catalog-private-fixture";
  const fetch = vi.spyOn(globalThis, "fetch").mockImplementation(async (_, init) =>
    init?.method === "PUT" ? Response.json({ detail: { code: "credential_unavailable", message: "凭据库不可用" } }, { status: 503 })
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
    expect(await screen.findByText("凭据库不可用")).toBeTruthy();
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
