// @vitest-environment jsdom
import { expect, it, vi } from "vitest";
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { api } from "./api/client";
import type { Schema } from "./api/contracts";
import { mountResource, useMockServer } from "./mocks/resource-test";
import { TaskControls } from "./TaskControls";

useMockServer();
const task: Schema["TaskDetail"] = {
  id: "fixture", title: "任务", status: "RESEARCHING", revision: 7,
  created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z",
  controls: { allowed_actions: ["pause", "cancel"] },
};

it("allows deliberate retention, never submits on Escape, and preserves retry identity", async () => {
  const submit = vi.spyOn(api, "control").mockRejectedValue(new Error("connection lost"));
  mountResource(<TaskControls task={task} />);
  const user = userEvent.setup();
  await user.click(screen.getByLabelText("任务控制"));
  await user.keyboard("{Escape}");
  expect(submit).not.toHaveBeenCalled();
  await user.click(screen.getByLabelText("任务控制"));
  await user.click(screen.getByLabelText(/允许保留/));
  await user.click(screen.getByText("确认取消任务"));
  await screen.findByRole("alert");
  expect(submit).toHaveBeenCalledWith(task.id, "cancel", {
    command_id: expect.any(String), expected_revision: 7, retention_policy: "retain_until_ttl",
  });
  await user.click(screen.getByText("确认取消任务"));
  expect(submit.mock.calls[1]).toEqual(submit.mock.calls[0]);
});

it("reports the pending stop without offering another cancellation", async () => {
  mountResource(<TaskControls task={{ ...task, status: "CANCELLING",
    controls: { allowed_actions: [], pending_action: "cancel" } }} />);
  await userEvent.setup().click(screen.getByLabelText("任务控制"));
  expect(screen.getByText(/正在等待工作进程或沙箱停止/)).toBeTruthy();
  expect(screen.queryByText("确认取消任务")).toBeNull();
});
