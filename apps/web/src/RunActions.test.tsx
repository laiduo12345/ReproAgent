// @vitest-environment jsdom
import { expect, it, onTestFinished, vi } from "vitest";
import { screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { http, HttpResponse } from "msw";
import { api } from "./api/client";
import { mountResource, useMockServer } from "./mocks/resource-test";
import { RunActions } from "./RunActions";
import { taskFor } from "./mocks/fixtures";
import { registerSandbox } from "./mocks/sandboxes";

const server = useMockServer();

it("requires confirmation, binds the selected version and reuses a transport retry", async () => {
  const task = await api.task("demo-8");
  const [run] = await api.runs(task.id);
  const send = vi.spyOn(api, "rerun").mockRejectedValue(new Error("offline"));
  mountResource(<RunActions task={task} run={run} />);
  const user = userEvent.setup();
  await user.click(screen.getByText("重跑此版本"));
  await user.keyboard("{Escape}");
  expect(send).not.toHaveBeenCalled();
  await user.click(screen.getByText("重跑此版本"));
  await user.click(screen.getByText("确认重跑"));
  await screen.findByRole("alert");
  await user.click(screen.getByText("确认重跑"));
  expect(send.mock.calls[0]).toEqual([task.id, run.run_id, {
    command_id: expect.any(String), package_version: run.package_version, expected_revision: task.revision,
  }]);
  expect(send.mock.calls[1]).toEqual(send.mock.calls[0]);
});

it("honors cancelled consent and opens an independent draft after explicit consent", async () => {
  const task = await api.task("demo-8");
  const [run] = await api.runs(task.id);
  const body = { command_id: "clone", expected_revision: task.revision, goal_version: run.goal_version!,
    source_run_id: run.run_id, package_version: run.package_version };
  const ask = vi.fn().mockResolvedValueOnce(false).mockResolvedValueOnce(true);
  await expect(api.clone(task.id, body, ask)).rejects.toThrow(/已取消/);
  const receipt = await api.clone(task.id, body, ask);
  expect(await api.clone(task.id, body, ask)).toEqual(receipt);
  expect(ask).toHaveBeenCalledTimes(2);
  const copy = await api.task(receipt.task_id);
  expect(copy.origin?.source_run_id).toBe(run.run_id);
  expect(copy.waiting_reason).toBe("confirm_goal");
  expect(copy.package_version).toBeFalsy();
  expect(await api.runs(copy.id)).toEqual([]);
  expect((await api.budget(copy.id)).charges).toEqual([]);
  await expect(api.run(copy.id, run.run_id)).rejects.toMatchObject({ status: 404 });
  await expect(api.budget(copy.id, run.run_id)).rejects.toMatchObject({ status: 404 });
  expect(await api.task(task.id)).toEqual(task);
});

it("leaves the selected report available while the next run starts", async () => {
  const task = await api.task("demo-8");
  const [run] = await api.runs(task.id);
  // A rerun mutates the shared MSW task and replaces its retained sandbox.
  const fixture = taskFor(task.id)!;
  const saved = structuredClone(fixture);
  onTestFinished(() => {
    Object.assign(fixture, { earlier: undefined, sourceRunId: undefined }, saved);
    registerSandbox(saved.detail, "STOPPED");
  });
  const original = await api.report(task.id, run.run_id);
  const command = {
    command_id: "new", expected_revision: task.revision, package_version: run.package_version!,
  };
  const receipt = await api.rerun(task.id, run.run_id, command);
  expect(await api.rerun(task.id, run.run_id, command)).toEqual(receipt);
  await expect(api.rerun(task.id, run.run_id, { ...command, expected_revision: receipt.revision }))
    .rejects.toMatchObject({ status: 409, detail: { code: "idempotency_conflict" } });
  const [latest, previous] = await api.runs(task.id);
  expect(latest.source_run_id).toBe(run.run_id);
  expect(receipt.run_id).toBe(latest.run_id);
  expect(previous.run_id).toBe(run.run_id);
  expect(await api.report(task.id, previous.run_id)).toEqual(original);
});

it("discards clone authorization on Escape or leaving the report", async () => {
  const task = await api.task("demo-8");
  const [run] = await api.runs(task.id);
  const clone = vi.spyOn(api, "clone");
  const scopes: (string | null)[] = [];
  server.use(http.post("*/api/tasks/demo-8/clone", ({ request }) => {
    scopes.push(request.headers.get("X-ReproAgent-Consent"));
    return HttpResponse.json({ detail: {
      code: "outbound_consent_required", message: "新模型和目的地", scope: "new",
    } }, { status: 403 });
  }));
  const user = userEvent.setup();
  const view = mountResource(<RunActions task={task} run={run} />);
  await user.click(screen.getByText("克隆任务"));
  await user.click(screen.getByText("创建克隆"));
  await screen.findByText("新模型和目的地");
  await user.keyboard("{Escape}");
  await screen.findByRole("alert");
  expect(scopes).toEqual([null]);
  await user.click(screen.getByText("创建克隆"));
  await screen.findByText("新模型和目的地");
  view.unmount();
  await expect(clone.mock.results[1].value).rejects.toThrow(/未克隆任务/);
  expect(scopes).toEqual([null, null]);
});
