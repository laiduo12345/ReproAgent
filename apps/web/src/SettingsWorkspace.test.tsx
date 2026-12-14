// @vitest-environment jsdom
import { expect, it, vi } from "vitest";
import { screen } from "@testing-library/react";
import { SettingsWorkspace } from "./SettingsWorkspace";
import { settings } from "./api/model-settings";
import { mountResource } from "./mocks/resource-test";

it("loads the real sandbox list independently of unfinished settings in ordinary mode", async () => {
  const fetch = vi.spyOn(globalThis, "fetch").mockResolvedValue(Response.json([]));
  const view = mountResource(<SettingsWorkspace />);
  try {
    expect(await screen.findByText("暂无本地沙箱")).toBeTruthy();
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(screen.queryByText("测试连接")).toBeNull();
    expect(screen.queryByText("活动中")).toBeNull();
    expect(screen.getByText("刷新").hasAttribute("disabled")).toBe(false);
    await expect(settings.defaults()).rejects.toThrow("尚未提供");
    expect(fetch).toHaveBeenCalledOnce();
    expect(fetch.mock.calls[0][0]).toBe("/api/sandboxes");
  } finally {
    view.unmount();
    fetch.mockRestore();
  }
});
