// @vitest-environment jsdom
import { expect, it, vi } from "vitest";
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { api } from "./api/client";
import { mountResource, useMockServer } from "./mocks/resource-test";
import { samplePlan } from "./mocks/pandas";
import { ResearchReviewActions, ReviewHistory } from "./ResearchReviewActions";
import { useResearchFeedback } from "./useResearchFeedback";

useMockServer();

it("keeps research feedback distinct from execution consent and reuses a failed intent", async () => {
  const task = await api.task("waiting-0");
  const draft = samplePlan(task.id);
  const send = vi.spyOn(api, "researchFeedback").mockRejectedValue(new Error("offline"));
  const confirm = vi.spyOn(api, "confirmPlan");
  function Review() {
    const feedback = useResearchFeedback(task, "v1", () => {});
    return <ResearchReviewActions feedback={feedback} disabled={feedback.busy} draft={draft} />;
  }
  mountResource(<Review />);
  const user = userEvent.setup();
  await user.click(screen.getByText("补充研究"));
  await user.type(screen.getByLabelText("补充要求"), "兼容 1.5");
  await user.click(screen.getByLabelText(draft.candidates[0].title));
  await user.click(screen.getByText("提交补研"));
  await screen.findByRole("alert");
  await user.click(screen.getByText("提交补研"));
  expect(send.mock.calls[0]).toEqual(send.mock.calls[1]);
  expect(send.mock.calls[0][1]).toMatchObject({ draft_version: draft.reference,
    keep_candidate_ids: [draft.candidates[0].candidate_id], feedback: "兼容 1.5" });
  expect(confirm).not.toHaveBeenCalled();
});

it("reads frozen choices and links the exact run", async () => {
  const task = await api.task("demo-8");
  mountResource(<ReviewHistory task={task} />);
  await userEvent.setup().click(screen.getByText("版本与勾选记录"));
  expect((await screen.findByText("运行 " + task.latest_run_id)).getAttribute("href")).toContain("?run=" + task.latest_run_id);
  expect(screen.getAllByText(/^已选 · /).length).toBeGreaterThan(0);
});
