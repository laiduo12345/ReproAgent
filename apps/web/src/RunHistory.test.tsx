// @vitest-environment jsdom
import { expect, it, onTestFinished, vi } from "vitest";
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useQuery } from "@tanstack/react-query";
import { Outlet, Route, Routes } from "react-router-dom";
import { api } from "./api/client";
import { frozenOracle } from "./api/report";
import { mountResource, useMockServer } from "./mocks/resource-test";
import { runFor, taskFor } from "./mocks/fixtures";
import { registerSandbox } from "./mocks/sandboxes";
import { ReportWorkspace } from "./ReportWorkspace";
import { TaskBudget } from "./TaskBudget";

useMockServer();
const id = "demo-8";
const first = id + "-run-1";

function Task() {
  const task = useQuery({ queryKey: ["task", id], queryFn: () => api.task(id) });
  return task.data && <Outlet context={task.data} />;
}

function mountReport() {
  mountResource(<Routes>
    <Route element={<Task />}><Route index element={<ReportWorkspace />} /></Route>
    <Route path="/tasks/:id/execution" element={<p>已进入执行页</p>} />
  </Routes>);
  return userEvent.setup();
}

function fixture() {
  const current = taskFor(id)!;
  const saved = structuredClone(current);
  onTestFinished(() => {
    Object.assign(current, { earlier: undefined, sourceRunId: undefined }, saved);
    registerSandbox(saved.detail, "STOPPED");
  });
  return current;
}

it("retries the original command even if the new run becomes latest before its receipt arrives", async () => {
  fixture();
  const rerun = api.rerun;
  const send = vi.spyOn(api, "rerun").mockImplementationOnce(async (...args) => {
    await rerun(...args);
    throw new Error("回执丢失");
  });
  const user = mountReport();
  await user.click(await screen.findByRole("button", { name: "运行操作" }));
  await user.click(await screen.findByText("重跑此版本"));
  await screen.findByText("回执丢失");
  await screen.findByRole("option", { name: /跟随最新运行 · 第 2 次运行/ });
  await user.click(screen.getByText("重试本次重跑"));
  await screen.findByText("已进入执行页");
  expect(send.mock.calls[1]).toEqual(send.mock.calls[0]);
  expect(await api.runs(id)).toHaveLength(2);
});

it("compares stages and attempts independently with each run's own patch, ZIP, budget and criteria", async () => {
  const current = fixture();
  const original = await api.run(id, first);
  const next = await api.rerun(id, first, { command_id: "compare", expected_revision: current.detail.revision,
    package_version: original.package_version! });
  current.detail.status = "COMPLETED";
  current.progress!.status = "FINISHED";
  const artifact = vi.spyOn(api, "downloadArtifact").mockResolvedValue();
  const zip = vi.spyOn(api, "downloadPackage").mockResolvedValue();
  const user = mountReport();
  await user.selectOptions(await screen.findByRole("combobox", { name: "并排对比" }), first);
  const region = within(await screen.findByRole("region", { name: "运行对比" }));
  const diff = within(region.getByRole("table", { name: "断言差异" }));
  expect(diff.getAllByText("id-dtype")).toHaveLength(2);
  expect(region.getByText(/0 项有差异/)).toBeTruthy();
  await user.selectOptions(region.getByLabelText("对比运行的方案与尝试"), first + "-attempt-2");
  expect(diff.getAllByText("仅左侧")).toHaveLength(2);
  expect(region.getByText(/2 项有差异/)).toBeTruthy();
  await waitFor(() => expect(region.getAllByText("冻结验证判据")).toHaveLength(2));
  const oldBill = region.getByText("对比运行账单").closest("details")!;
  const newBill = region.getByText("所选运行账单").closest("details")!;
  expect(oldBill.open || newBill.open).toBe(false);
  await user.click(region.getByText("对比运行账单"));
  await user.click(region.getByText("所选运行账单"));
  await waitFor(() => expect(oldBill.textContent).toContain("环境下载 2 秒"));
  await waitFor(() => expect(newBill.textContent).toContain("环境下载 0 秒"));
  expect(oldBill.textContent).toContain("2 次迭代");
  expect(oldBill.textContent).not.toContain("4 次迭代");
  await user.click(region.getAllByRole("button", { name: "下载方案补丁" })[1]);
  await user.click(region.getAllByRole("button", { name: "下载复现包" })[0]);
  expect(artifact).toHaveBeenCalledWith(id, first + "-convert-int64.patch");
  expect(zip).toHaveBeenCalledWith(id, next.run_id);
  await user.selectOptions(screen.getByLabelText("并排对比"), "");
  await screen.findByRole("button", { name: /读取 CSV 时指定 nullable Int64/ });
  const bill = screen.getByText("运行账单");
  await user.click(bill);
  await user.click(screen.getByLabelText("查看整个任务"));
  await screen.findByText(/4 次迭代/);
  expect(bill.closest("details")?.textContent).toContain("1 轮检索");
});

it("does not substitute another task, package hash or run for an archived oracle", async () => {
  const current = taskFor(id)!;
  const run = (await runFor(current))!;
  const history = await api.researchVersions(id);
  expect(frozenOracle(run, history)).toBeTruthy();
  expect(frozenOracle({ ...run, task_id: "other" }, history)).toBeUndefined();
  expect(frozenOracle({ ...run, run_id: "other" }, history)).toBeUndefined();
  expect(frozenOracle({ ...run, package_version: { ...run.package_version!, content_hash: "f".repeat(64) } }, history)).toBeUndefined();
});

it("refuses a comparison response whose frozen version disagrees with the selected history row", async () => {
  const original = await api.run(id, first);
  const other = { ...original, run_id: "other" };
  vi.spyOn(api, "runs").mockResolvedValue([original, other]);
  vi.spyOn(api, "run").mockImplementation(async (_, run) => run === first ? original : {
    ...other, package_version: { ...other.package_version!, version: 9 },
  });
  const user = mountReport();
  await user.selectOptions(await screen.findByLabelText("并排对比"), "other");
  await screen.findByText(/无法核对这两次运行/);
  expect(screen.queryByLabelText("运行对比")).toBeNull();
  expect(screen.queryByText("对比运行账单")).toBeNull();
});

it("keeps archived verification and metadata without requesting missing or corrupt files", async () => {
  const run = (await runFor(taskFor(id)!))!;
  const patch = run.attempts[0].attempt.patch!;
  const hash = patch.sha256;
  run.report = { ...run.report!, available: false, unavailable_reason: "missing" };
  run.artifacts = [run.report, { ...patch, available: false, unavailable_reason: "mismatch" }];
  vi.spyOn(api, "run").mockResolvedValue(run);
  const requests = vi.spyOn(globalThis, "fetch");
  const user = mountReport();
  await screen.findByText(/以下展示归档摘要/);
  expect(screen.getByRole("row", { name: /id-dtype/ }).textContent).toContain("实际 Int64");
  await user.click(screen.getByRole("button", { name: "运行文件" }));
  await user.click(screen.getByRole("tab", { name: "代码改动" }));
  expect(screen.getByText(/文件与归档元数据不一致 · 仅保留元数据/)).toBeTruthy();
  expect(screen.getAllByText(new RegExp(hash)).length).toBeGreaterThan(0);
  expect(screen.queryByRole("button", { name: "下载方案补丁" })).toBeNull();
  expect(screen.queryByRole("button", { name: "下载原始报告" })).toBeNull();
  expect(screen.queryByRole("alert")).toBeNull();
  await user.click(screen.getByRole("button", { name: /读取后转换列类型/ }));
  expect(requests.mock.calls.some(([url]) => String(url).includes("/artifacts/"))).toBe(false);
  await user.click(screen.getByRole("tab", { name: "代码改动" }));
  expect(screen.getByRole("button", { name: "下载方案补丁" })).toBeTruthy();
  await screen.findByText("复制补丁");
});

it("separates estimates, reservations, missing timings and unknown prices from task totals", async () => {
  const bill = await api.budget(id);
  const model = bill.charges.find(c => c.category === "model")!;
  model.estimate_basis = "宿主费率 100 微美元/千 Token";
  bill.limits.max_cost_usd_micros = 50_000;
  bill.reserved.cost_usd_micros = 9;
  bill.remaining.cost_usd_micros = 49_971;
  bill.limits.max_execution_ms = 60_000;
  bill.remaining.execution_ms = 56_800;
  bill.charges.push({ ...model, measurement: "actual", estimate_basis: null, reservation_id: "free",
    amounts: { ...model.amounts, tokens: 11, cost_usd_micros: null } });
  bill.charges.push({ ...model, status: "reserved", settled_at: null, reservation_id: "hold",
    amounts: { ...model.amounts, tokens: 90, cost_usd_micros: 9 } });
  const compute = bill.charges.find(c => c.category === "compute")!;
  compute.scheduling_ms = null;
  compute.amounts.record_bytes = 2 ** 21;
  vi.spyOn(api, "budget").mockResolvedValueOnce(bill);
  mountResource(<TaskBudget task={await api.task(id)} />);
  const user = userEvent.setup();
  await user.click(screen.getByLabelText("任务预算"));
  const dialog = await screen.findByRole("dialog");
  await screen.findByText(/逐笔明细/);
  const cells = (name: string) => [...screen.getByText(name).closest("tr")!.cells].slice(1).map(cell => cell.lastElementChild?.textContent);
  expect(cells("费用（美元）")).toEqual(["0.05", "0.000009", "0.00002", "0.049971"]);
  expect(cells("执行时间（秒）")).toEqual(["60", "0", "3.2", "56.8"]);
  expect(dialog.textContent).not.toMatch(/微美元| ms/);
  expect(dialog.textContent).toContain("实际 · 11 Token · 费用未知");
  expect(dialog.textContent).toContain("预估 · 200 Token · $0.00002");
  expect(dialog.textContent).toContain("预留中 · 90 Token · $0.000009");
  expect(dialog.textContent).toContain("2 MB 运行记录");
  expect(dialog.textContent).toContain("本地调度 未记录");
  expect(dialog.textContent).toContain("宿主费率 0.1 美元/百万 Token");
  await user.click(screen.getByLabelText("仅看所选运行"));
  await screen.findByText("第 1 次运行");
  expect(dialog.textContent).not.toContain(first);
  expect(dialog.textContent).not.toContain("1 轮检索");
});

it("rejects a bill containing charges from another run", async () => {
  const bill = await api.budget(id, first);
  bill.charges[0].run_id = "unrelated";
  vi.spyOn(api, "budget").mockResolvedValue(bill);
  const user = mountReport();
  await user.click(await screen.findByText("运行账单"));
  await screen.findByText("无法读取账单。");
  expect(screen.queryByText(/200 Token/)).toBeNull();
});
