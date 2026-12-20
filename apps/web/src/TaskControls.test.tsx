// @vitest-environment jsdom
import { expect, it, vi } from "vitest";
import { screen, waitFor } from "@testing-library/react";
import { useQuery } from "@tanstack/react-query";
import userEvent from "@testing-library/user-event";
import { api } from "./api/client";
import type { Schema } from "./api/contracts";
import { mountResource, useMockServer } from "./mocks/resource-test";
import { snapshot } from "./mocks/sandboxes";
import { TaskControls } from "./TaskControls";
import { TaskManagement } from "./TaskManagement";

useMockServer();
const task: Schema["TaskDetail"] = {
  id: "fixture", title: "任务", status: "RESEARCHING", revision: 7,
  created_at: "2026-01-01T00:00:00Z", updated_at: "2026-01-01T00:00:00Z",
  controls: { allowed_actions: ["pause", "cancel"] },
};

it("moves focus through management actions, dismisses on Escape and opens the original dialog", async () => {
  const user = userEvent.setup();
  mountResource(<TaskManagement task={task} />);
  const trigger = screen.getByRole("button", { name: "任务管理" });
  expect(screen.queryByRole("menu")).toBeNull();
  await user.click(trigger);
  const budget = await screen.findByRole("menuitem", { name: "任务预算" });
  budget.focus();
  await user.keyboard("{ArrowDown}");
  expect(document.activeElement).toBe(screen.getByRole("menuitem", { name: "外发记录" }));
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("menu")).toBeNull();
  expect(document.activeElement).toBe(trigger);
  await user.keyboard("{ArrowDown}{ArrowUp}{Enter}");
  expect(screen.queryByRole("menu")).toBeNull();
  expect(screen.getByRole("dialog", { name: "任务控制" })).toBeTruthy();
  await user.keyboard("{Escape}");
  expect(screen.queryByRole("dialog")).toBeNull();
});

it("keeps a pending control reachable outside the menu without duplicating it", async () => {
  mountResource(<TaskManagement task={{ ...task, controls: { allowed_actions: ["cancel"], pending_action: "pause" } }} />);
  expect(screen.getByRole("button", { name: "任务控制" }).textContent).toContain("等待暂停");
  await userEvent.click(screen.getByRole("button", { name: "任务管理" }));
  expect(screen.queryByRole("menuitem", { name: "任务控制" })).toBeNull();
});

function LiveControls({ id }: { id: string }) {
  const { data } = useQuery({ queryKey: ["task", id], queryFn: () => api.task(id) });
  return data && <>
    <output>{data.status}</output>
    <TaskControls task={data} />
  </>;
}

it("resumes the paused stage after reload with a new revision and cancels the queued job", async () => {
  const user = userEvent.setup();
  const post = vi.spyOn(api, "control");
  const first = mountResource(<LiveControls id="demo-3" />);
  await user.click(await screen.findByLabelText("任务控制"));
  await user.click(screen.getByText("暂停任务"));
  await screen.findByText("PAUSED");
  first.unmount();
  mountResource(<LiveControls id="demo-3" />);
  await user.click(await screen.findByLabelText("任务控制"));
  await user.click(screen.getByText("恢复任务"));
  await screen.findByText("RESEARCHING");
  await user.click(screen.getByLabelText("任务控制"));
  await user.click(screen.getByText("确认取消任务"));
  await screen.findByText("CANCELLED");
  expect(post.mock.calls.map(([, action, body]) => [action, body.expected_revision]))
    .toEqual([["pause", 0], ["resume", 1], ["cancel", 2]]);
  expect(new Set(post.mock.calls.map(([, , body]) => body.command_id)).size).toBe(3);
  expect(post.mock.calls[2][2]).toMatchObject({ retention_policy: "destroy_on_stop" });
});

it("keeps a live sandbox in CANCELLING until the supervisor confirms retention at its original deadline", async () => {
  const user = userEvent.setup();
  const original = snapshot().find(row => row.task_id === "demo-4")!.ttl_expires_at;
  const first = mountResource(<LiveControls id="demo-4" />);
  await user.click(await screen.findByLabelText("任务控制"));
  await screen.findByText(/活动中/);
  expect(screen.queryByText(/修订 \d+/)).toBeNull();
  expect(screen.queryByText(/sb-demo-8/)).toBeNull();
  await user.click(screen.getByLabelText(/允许保留/));
  await user.click(screen.getByText("确认取消任务"));
  await screen.findByText("CANCELLING");
  first.unmount();
  const { client } = mountResource(<LiveControls id="demo-4" />);
  await user.click(await screen.findByLabelText("任务控制"));
  await screen.findByText(/正在等待工作进程或沙箱停止/);
  expect(screen.queryByText("CANCELLED")).toBeNull();
  expect(screen.queryByText("确认取消任务")).toBeNull();
  snapshot(Date.now() + 1500);
  await client.invalidateQueries({ queryKey: ["task", "demo-4"] });
  await client.invalidateQueries({ queryKey: ["sandboxes"] });
  await screen.findByText("CANCELLED");
  await screen.findByText(/已停止/);
  expect(screen.getByText(/原定到期时间/).textContent).toContain(new Date(original).toLocaleString());
});

it("shows a pending pause without changing the running status and restores checkpoint details", async () => {
  const user = userEvent.setup();
  const open = () => user.click(screen.getByLabelText("任务控制"));
  const first = mountResource(<TaskControls task={{ ...task, controls: {
    allowed_actions: ["cancel"], pending_action: "pause",
  } }} />);
  await open();
  expect(screen.getByText(/已请求暂停/)).toBeTruthy();
  expect(screen.queryByText("暂停任务")).toBeNull();
  first.unmount();
  const post = vi.spyOn(api, "control").mockRejectedValue(new Error("offline"));
  mountResource(<TaskControls task={{ ...task, revision: 8, status: "PAUSED", controls: {
    allowed_actions: ["resume"], resume_stage: "RESEARCHING",
    checkpoint: { checkpoint_id: "checkpoint", job_id: "job", operation_id: "op", boundary: "publication",
      expires_at: Date.now() + 10000, sha256: "c".repeat(64) },
  } }} />);
  await open();
  expect(screen.getByText(/发布已保存的阶段结果/)).toBeTruthy();
  expect(screen.getByText(/断点有效至/)).toBeTruthy();
  expect(screen.queryByText(/断点证据|SHA-256|作业 job/)).toBeNull();
  screen.getByText("恢复任务").focus();
  await user.keyboard("{Enter}");
  await waitFor(() => expect(post).toHaveBeenCalledWith(task.id, "resume", {
    expected_revision: 8, command_id: expect.any(String),
  }));
});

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
