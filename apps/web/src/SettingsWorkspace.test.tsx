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
    expect(fetch.mock.calls.some(([url]) => String(url).startsWith("/api/settings/"))).toBe(true);
    expect(fetch.mock.calls.some(([url]) => String(url).startsWith("/api/mock/"))).toBe(false);
  } finally {
    view.unmount();
    fetch.mockRestore();
  }
});
