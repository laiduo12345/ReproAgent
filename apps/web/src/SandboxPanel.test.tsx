// @vitest-environment jsdom
import { beforeEach, expect, it, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { api } from "./api/client";
import { sandboxes } from "./api/resources";
import { registerSandbox, snapshot } from "./mocks/sandboxes";
import { mountResource, useMockServer } from "./mocks/resource-test";
import { SandboxPanel } from "./SandboxPanel";

vi.mock("./api/client", async (original) => ({
  ...await original<typeof import("./api/client")>(), isMock: true,
}));
const server = useMockServer();
const id = "sb-demo-4";
beforeEach(() => {
  registerSandbox({ id: "demo-4", title: "活动实验" });
  registerSandbox({ id: "demo-8", title: "保留实验" }, "STOPPED");
  registerSandbox({ id: "demo-9", title: "过期实验" }, "EXPIRED");
});

it("shows the acknowledgement before stop, freezes runtime and refreshes occupancy", async () => {
  const user = userEvent.setup();
  const { client } = mountResource(<SandboxPanel />);
  client.setQueryDefaults(["dashboard"], { gcTime: Infinity });
  client.setQueryData(["dashboard"], await api.dashboard());
  const row = within((await screen.findByText("活动实验")).closest("tr")!);
  expect(row.getByRole("link").getAttribute("href")).toBe("/tasks/demo-4");
  expect(row.getByText("内存 146 MiB / 512 MiB")).toBeTruthy();
  expect(row.getByText("CPU 0.32 / 1 核")).toBeTruthy();
  expect(screen.queryByText(id)).toBeNull();
  expect(screen.getByText("已过期")).toBeTruthy();
  await user.click(row.getByRole("button", { name: "停止" }));
  await user.click(screen.getByLabelText(/保留已停止/));
  await user.click(screen.getByRole("button", { name: "确认停止" }));
  await row.findByText("等待停止");
  expect(row.getByText("活动中")).toBeTruthy();
  expect(row.getByRole("button", { name: "释放" }).hasAttribute("disabled")).toBe(true);
  await expect(sandboxes.control(id, "release", "destroy_on_stop")).rejects.toMatchObject({ status: 409 });
  await row.findByText("已停止", {}, { timeout: 3500 });
  await waitFor(() => expect(client.getQueryState(["dashboard"])?.isInvalidated).toBe(true));
  expect((await api.dashboard()).sandbox_usage.used).toBe(0);
  const end = snapshot()[0].stopped_at;
  await user.click(row.getByRole("button", { name: "释放" }));
  await user.keyboard("{Escape}");
  expect(snapshot()[0].requested_action).toBeNull();
  await user.click(row.getByRole("button", { name: "释放" }));
  await user.click(screen.getByRole("button", { name: "确认释放" }));
  await row.findByText("等待释放");
  expect(snapshot(Date.now() + 2000)[0]).toMatchObject({ status: "DESTROYED", stopped_at: end });
});

it("destroys on default stop and forces cleanup after TTL even if retained", async () => {
  await sandboxes.control(id, "stop", "destroy_on_stop");
  expect(snapshot(Date.now() + 1500)[0].status).toBe("DESTROYED");
  registerSandbox({ id: "demo-4", title: "实验" }, "STOPPED");
  const { ttl_expires_at } = snapshot()[0];
  expect(snapshot(Date.parse(ttl_expires_at))[0].status).toBe("EXPIRED");
  expect(snapshot(Date.parse(ttl_expires_at) + 31_000)[0]).toMatchObject({ status: "DESTROYED", cleanup: "ttl_expired" });
});

it("keeps the last status on read failure and blocks actions until refresh", async () => {
  const user = userEvent.setup();
  mountResource(<SandboxPanel />);
  const row = within((await screen.findByText("活动实验")).closest("tr")!);
  server.use(http.get("*/api/sandboxes", () => HttpResponse.error(), { once: true }));
  await user.click(screen.getByRole("button", { name: "刷新" }));
  await screen.findByRole("alert");
  expect(row.getByText("活动中")).toBeTruthy();
  expect(row.getByRole("button", { name: "停止" }).hasAttribute("disabled")).toBe(true);
  await user.click(screen.getByRole("button", { name: "重试" }));
  await waitFor(() => expect(row.getByRole("button", { name: "停止" }).hasAttribute("disabled")).toBe(false));
});

it("reads the competing action on 409 and never reports a cleanup retry as a release", async () => {
  const user = userEvent.setup();
  const latest = snapshot().map(row => row.sandbox_id === id ? {
    ...row, requested_action: "release" as const, cleanup: "retry" as const,
    action_requested_at: new Date().toISOString(),
  } : row);
  server.use(http.post("*/api/sandboxes/:id/stop", () => {
    server.use(http.get("*/api/sandboxes", () => HttpResponse.json(latest)));
    return HttpResponse.json({ detail: { code: "sandbox_conflict", message: "已提交释放" } }, { status: 409 });
  }));
  mountResource(<SandboxPanel />);
  const row = within((await screen.findByText("活动实验")).closest("tr")!);
  await user.click(row.getByText("停止"));
  await user.click(screen.getByText("确认停止"));
  await row.findByText("等待释放");
  expect(row.getByText(/回收尚未确认/)).toBeTruthy();
  expect(row.getByText("活动中")).toBeTruthy();
  expect(row.getByText("释放").hasAttribute("disabled")).toBe(true);
  expect(row.queryByText("已销毁")).toBeNull();
});
