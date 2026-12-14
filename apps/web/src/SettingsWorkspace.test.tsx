// @vitest-environment jsdom
import { expect, it, vi } from "vitest";
import { screen } from "@testing-library/react";
import { SettingsWorkspace } from "./SettingsWorkspace";
import { settings } from "./api/model-settings";
import { sandboxes } from "./api/resources";
import { mountResource } from "./mocks/resource-test";

it("does not query simulated endpoints or allow changes in ordinary mode", async () => {
  const fetch = vi.spyOn(globalThis, "fetch");
  const view = mountResource(<SettingsWorkspace />);
  try {
    expect(screen.getByText(/设置接口尚未接入/)).toBeTruthy();
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(screen.queryByText("测试连接")).toBeNull();
    expect(screen.queryByText("活动中")).toBeNull();
    expect(screen.getByText("刷新").hasAttribute("disabled")).toBe(true);
    await expect(settings.defaults()).rejects.toThrow("尚未提供");
    await expect(sandboxes.control("mock", "stop", "destroy_on_stop")).rejects.toThrow("尚未提供");
    expect(fetch).not.toHaveBeenCalled();
  } finally {
    view.unmount();
    fetch.mockRestore();
  }
});
