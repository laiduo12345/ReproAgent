// @vitest-environment jsdom
import { expect, it, vi } from "vitest";
import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Approvals } from "./Approvals";
import { api } from "./api/client";
import { listTasks, taskFor } from "./mocks/fixtures";
import { mountResource, useMockServer } from "./mocks/resource-test";

useMockServer();

it("keeps a request pending on Escape and sends a reasoned decision with the observed version", async () => {
  const task = taskFor(listTasks().find((t) => t.waiting_reason === "budget_exhausted")!.id)!.detail;
  const user = userEvent.setup();
  const post = vi.spyOn(api, "decide");
  mountResource(<Approvals task={task} />);
  const open = () => user.click(screen.getByLabelText("人工审批"));
  await open();
  await screen.findByText("追加并重新开始");
  await user.keyboard("{Escape}");
  expect(post).not.toHaveBeenCalled();
  await open();
  await user.type(await screen.findByLabelText("决策理由"), "停止研究");
  await user.click(screen.getByText("拒绝"));
  await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
  expect(post.mock.calls[0][2]).toMatchObject({
    expected_revision: task.revision, reason: "停止研究", action: "deny", command_id: expect.any(String),
  });
  await screen.findByText(/拒绝 · 停止研究/);
});
