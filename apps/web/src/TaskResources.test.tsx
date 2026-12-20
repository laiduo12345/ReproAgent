// @vitest-environment jsdom
import { expect, it, vi } from "vitest";
import { fireEvent, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { api } from "./api/client";
import { goalReference } from "./api/contracts";
import { mountResource, useMockServer } from "./mocks/resource-test";
import { TaskResources } from "./TaskResources";

const server = useMockServer();

async function setup() {
  const { id } = await api.createTask({});
  await api.advanceDemo(id, "prepare_goal", 0);
  await api.confirmGoal(id, { reviewed: goalReference(await api.goal(id)), expected_revision: 1 });
  await api.advanceDemo(id, "prepare_plan", 2);
  const plan = await api.plan(id);
  const onApplied = vi.fn();
  const onEditing = vi.fn();
  mountResource(<TaskResources id={id} revision={3} plan={plan} disabled={false}
    onApplied={onApplied} onEditing={onEditing} />);
  await screen.findByText("默认额度");
  expect(screen.getByTitle("CPU / 内存 / 磁盘").textContent).toContain("20 GiB");
  expect(screen.queryByText(/任务磁盘接近上限/)).toBeNull();
  const user = userEvent.setup();
  await user.click(screen.getByText("调整"));
  expect(screen.getByText(/任务磁盘接近上限/)).toBeTruthy();
  expect(onEditing).toHaveBeenCalledWith(true);
  return { id, user, onEditing, onApplied, plan };
}

it("cancels local edits, previews the initial values and applies a new reviewed version", async () => {
  const { id, user, onEditing, onApplied, plan } = await setup();
  const disk = () => screen.getByLabelText("磁盘") as HTMLInputElement;
  fireEvent.change(disk(), {target: {value: "9"}});
  await user.click(screen.getByText("取消"));
  expect(onApplied).not.toHaveBeenCalled();
  expect(onEditing).toHaveBeenLastCalledWith(false);
  await user.click(screen.getByText("调整"));
  expect(disk().value).toBe("20");
  fireEvent.change(disk(), {target: {value: "0"}});
  await user.click(screen.getByText("应用到本任务"));
  expect(screen.getByRole("alert").textContent).toContain("磁盘");
  await user.click(screen.getByText("恢复初始值"));
  expect(disk().value).toBe("20");
  fireEvent.change(disk(), {target: {value: "12"}});
  await user.click(screen.getByText("应用到本任务"));
  await waitFor(() => expect(onApplied).toHaveBeenCalledOnce());
  expect(onApplied.mock.calls[0][0].initial.disk_bytes).toBe(20 * 2 ** 30);
  const next = await api.plan(id);
  expect(next.reference.version).toBe(plan.reference.version + 1);
  expect(next.environment_spec).toEqual({ ...plan.environment_spec, disk_bytes: 12 * 2 ** 30 });
  expect(next.candidates).toEqual(plan.candidates);
});

it("warns before approval if the creation snapshot exceeds the current host", async () => {
  server.use(http.get("*/api/resources/capabilities", () => HttpResponse.json({
    cpu_millicores: 2000, memory_bytes: 4 * 2 ** 30, available_bytes: 2 ** 30, layer_quota: false,
    disk_free_bytes: 2 * 2 ** 30, disk_total_bytes: 4 * 2 ** 30,
  })));
  const { user } = await setup();
  await user.click(screen.getByText("取消"));
  expect((await screen.findByRole("alert")).textContent).toContain("磁盘额度超过当前主机容量");
});
