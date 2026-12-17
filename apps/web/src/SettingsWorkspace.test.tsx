// @vitest-environment jsdom
import { expect, it, vi } from "vitest";
import { screen } from "@testing-library/react";
import { SettingsWorkspace } from "./SettingsWorkspace";
import { mountResource } from "./mocks/resource-test";

it("keeps sandbox controls available if the host settings cannot be loaded", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockImplementation(async (url) =>
    String(url) === "/api/sandboxes" ? Response.json([]) : new Response(null, { status: 503 }));
  const view = mountResource(<SettingsWorkspace />);
  try {
    expect(await screen.findByText("暂无本地沙箱")).toBeTruthy();
    expect(screen.getByText("刷新").hasAttribute("disabled")).toBe(false);
    expect(screen.getByRole("link", { name: /模型配置/ }).getAttribute("href")).toBe("/settings/models");
    expect(fetch.mock.calls.map(([url]) => url).sort()).toEqual([
      "/api/sandboxes", "/api/settings/defaults",
    ]);
  } finally {
    view.unmount();
    fetch.mockRestore();
  }
});
