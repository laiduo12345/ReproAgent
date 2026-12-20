// @vitest-environment jsdom
import { createHash, webcrypto } from "node:crypto";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Outlet, Route, Routes } from "react-router-dom";
import { api, ApiRequestError } from "./api/client";
import type { Schema } from "./api/contracts";
import { createdAt, sampleGoal, samplePlan, sampleVersion } from "./mocks/pandas";
import { buildReport } from "./mocks/report";
import { ReportWorkspace } from "./ReportWorkspace";

const id = "task20";
const run = "run20";
const task: Schema["TaskDetail"] = {
  id, title: "CSV", latest_run_id: run, revision: 5, status: "COMPLETED",
  goal_version: sampleVersion(id, "goal"), package_version: sampleVersion(id, "package"),
  created_at: createdAt, updated_at: createdAt,
};
let summary: Schema["ReportResponse"];
let files: Map<string, string>;
let doc: {
  task_id?: string; schema_version?: number; mode?: string; primary_verification_id?: string;
  baseline: { task_id: string; run_id: string };
  environment_changes?: Record<string, string[]>;
  attempts: { candidate_id: string; attempt_id: string; patch: Schema["ArtifactRef"] | null }[];
  verifications: Schema["VerificationResult"][];
};

beforeEach(async () => {
  vi.stubGlobal("crypto", webcrypto);
  ({ response: summary, files } = await buildReport(id, run));
  doc = JSON.parse(files.get("report.json")!);
  vi.spyOn(api, "runs").mockResolvedValue([]);
  vi.spyOn(api, "report").mockResolvedValue(summary);
  vi.spyOn(api, "plan").mockResolvedValue(samplePlan(id));
  vi.stubGlobal("fetch", vi.fn(async (path: string) => {
    const text = files.get(path.split("/").pop()!);
    return text == null ? new Response(null, { status: 404 }) : new Response(text);
  }));
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

function publish() {
  const text = JSON.stringify(doc);
  files.set("report.json", text);
  summary.report.size_bytes = new TextEncoder().encode(text).length;
  summary.report.sha256 = createHash("sha256").update(text).digest("hex");
}

function mount(context = task) {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <MemoryRouter>
        <Routes>
          <Route element={<Outlet context={context} />}>
            <Route index element={<ReportWorkspace />} />
          </Route>
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return userEvent.setup();
}

const button = (name: string) => screen.getByRole("button", { name });
const tab = (name: string) => screen.getByRole("tab", { name });
const firstAttempt = () => screen.findByRole("button", { name: /读取 CSV 时指定 nullable Int64/ });
const secondAttempt = () => screen.findByRole("button", { name: /读取后转换列类型/ });
const hero = () => screen.getByRole("region", { name: "运行主裁决" });

function history() {
  const earlier: Schema["RunSummary"] = {
    task_id: id, run_id: run, status: "FINISHED", kind: "execute", confirmation_id: null,
    created_at: createdAt, updated_at: createdAt, verdict: summary.verification.verdict,
    selected_candidate_ids: doc.attempts.map((attempt) => attempt.candidate_id),
    goal_version: task.goal_version!, package_version: task.package_version!,
    report: { ...summary.report, available: true, unavailable_reason: null },
    reproduction_package: null,
  };
  const latest: Schema["RunSummary"] = {
    ...earlier, run_id: "latest", status: "RUNNING", report: null, verdict: null,
    package_version: { ...task.package_version!, version: 10 },
  };
  vi.mocked(api.runs).mockResolvedValue([latest, earlier]);
  const plan = samplePlan(id);
  const detail: Schema["RunDetail"] = {
    ...earlier, verification: summary.verification, attempts: [],
    candidates: plan.candidates.map((candidate) => ({ ...candidate, title: "冻结来源" })),
    source_evidence: plan.source_evidence,
    artifacts: [{ ...summary.report, artifact_id: "removed-log", available: false, unavailable_reason: "missing" }],
  };
  vi.spyOn(api, "run").mockResolvedValue(detail);
  return { detail, context: { ...task, latest_run_id: latest.run_id, status: "EXECUTING" as const,
    package_version: latest.package_version } };
}

it("opens a frozen report during a later run and returns to live execution without mixing plan data", async () => {
  const { context } = history();
  const original = sampleGoal(id);
  original.goal.value = "复现 `batch` 参数问题";
  original.constraints = [{ ...original.goal, value: "保留输入文件" }];
  const later = sampleGoal(id);
  later.content_hash = "0".repeat(64);
  later.goal.value = "新目标";
  vi.spyOn(api, "researchVersions").mockResolvedValue({
    revision: 5, goals: [later, original], drafts: [], packages: [], analyzing_execution: false, can_continue: false,
  });
  const zip = vi.spyOn(api, "downloadPackage").mockResolvedValue();
  const user = mount(context);
  const selector = await screen.findByRole("combobox", { name: "运行记录" });
  await user.selectOptions(selector, run);
  await screen.findByRole("heading", { name: "冻结来源（方案 1）" });
  expect(screen.getByLabelText("方案与尝试").textContent).toContain("冻结来源（方案 2）");
  expect(api.plan).not.toHaveBeenCalled();
  expect(api.report).toHaveBeenCalledWith(id, run);
  expect(hero().textContent).not.toContain(run);
  expect(hero().textContent).toContain("冻结来源");
  expect(hero().textContent).not.toContain("新目标");
  expect(within(hero()).getByText("batch").tagName).toBe("CODE");
  await user.click(screen.getByText(/验收标准与冻结约束/));
  expect(within(hero()).getByText(/保留输入文件/)).toBeTruthy();
  expect(selector.textContent).not.toContain(run);
  expect(screen.getByText(/1 个工件暂不可用/)).toBeTruthy();
  await user.click(button("运行文件"));
  await user.click(button("下载复现包"));
  expect(zip).toHaveBeenCalledWith(id, run);
  await user.selectOptions(selector, "");
  await screen.findByText("实验进行中");
  expect(screen.queryByText("冻结来源")).toBeNull();
  expect(screen.queryByRole("region", { name: "运行主裁决" })).toBeNull();
});

it.each([null, "TaskDiskLimit", "DiskMonitorUnavailable", "TaskMemoryLimit"])(
  "keeps resource stops in the verdict and collapses ordinary peaks below the results (%s)", async stop => {
    const { context, detail } = history();
    detail.resources = {
      cpu_millicores: 2000, memory_bytes: 2 ** 31, disk_bytes: 20 * 2 ** 30, disk_mode: "monitor",
      peak_cpu: 820, peak_memory: 2 ** 28, peak_disk: 120 * 2 ** 20, stop,
    };
    const user = mount(context);
    await user.selectOptions(await screen.findByRole("combobox", { name: "运行记录" }), run);
    const table = (await screen.findByText("确认上限")).closest("table")!;
    if (stop) {
      expect(hero().contains(table)).toBe(true);
      expect(table.closest("details")).toBeNull();
      const alert = within(hero()).getByRole("alert");
      expect(alert.textContent).toContain("实验已停止");
      expect(alert.textContent?.includes("监控磁盘占用")).toBe(stop !== "TaskMemoryLimit");
    } else {
      expect(hero().contains(table)).toBe(false);
      const panel = table.closest("details")!;
      expect(panel.open).toBe(false);
      expect(panel.querySelector("summary")?.textContent).toContain("0.82 核 / 256 MiB / 120 MiB");
      expect(panel.nextElementSibling?.textContent).toContain("运行账单");
      await user.click(panel.querySelector("summary")!);
      expect(panel.open).toBe(true);
      expect(panel.textContent).toContain("20 GiB");
      expect(panel.textContent).not.toContain("磁盘监控");
    }
  },
);

it("never falls back to the current report on a foreign history response", async () => {
  const { context, detail } = history();
  vi.mocked(api.run).mockResolvedValue({ ...detail, task_id: "other" });
  const user = mount(context);
  await user.selectOptions(await screen.findByRole("combobox", { name: "运行记录" }), run);
  await screen.findByText(/无法读取所选运行/);
  expect(api.report).not.toHaveBeenCalled();
});

it("keeps the primary verdict while switching independently ordered attempts and evidence", async () => {
  doc.attempts.reverse();
  publish();
  const download = vi.spyOn(api, "downloadArtifact").mockResolvedValue();
  const zip = vi.spyOn(api, "downloadPackage").mockResolvedValue();
  const user = mount();
  const first = await firstAttempt();
  expect(first.getAttribute("aria-pressed")).toBe("true");
  expect(first.textContent).toContain("主裁决");
  expect(first.textContent).toContain("2/2 检查通过");
  expect(screen.getByText("2 个方案 · 2 次尝试 · 1 次有条件通过")).toBeTruthy();
  expect(screen.getByText(samplePlan(id).observed_behavior)).toBeTruthy();
  expect(screen.getByText(samplePlan(id).expected_behavior)).toBeTruthy();
  expect(fetch).toHaveBeenCalledTimes(1);
  const row = screen.getByRole("row", { name: /id-dtype/ });
  expect(row.textContent).toContain("观察到故障");
  expect(row.textContent).toContain("预期 float64");
  expect(row.textContent).toContain("实际 Int64");
  expect(within(screen.getByRole("row", { name: /missing-ids/ })).getByText("无此项")).toBeTruthy();
  await user.click(screen.getByText("验证证据"));
  await user.click(button("下载独立验证 · 检查 1"));
  await waitFor(() => expect(download).toHaveBeenCalledWith(id, "read-int64.txt"));
  await user.click(tab("原理与步骤"));
  expect(screen.getByRole("link", { name: /pandas.read_csv.html/ })).toBeTruthy();
  expect(screen.getByText(samplePlan(id).candidates[0].steps[0])).toBeTruthy();
  expect(screen.getByText(samplePlan(id).candidates[0].prerequisites[0])).toBeTruthy();
  await user.keyboard("{ArrowRight}");
  await screen.findByText("复制补丁");
  await user.click(await secondAttempt());
  expect(tab("结论与验证").getAttribute("aria-selected")).toBe("true");
  expect(hero().textContent).toContain("有条件验证通过");
  expect(hero().textContent).toContain("读取 CSV 时指定 nullable Int64");
  expect(hero().textContent).toContain("全部 2 项独立检查");
  expect(hero().textContent).toContain("另有 1 次尝试证据不足");
  expect(screen.getByLabelText("方案与尝试").textContent).not.toContain("run20-attempt");
  expect(screen.getByLabelText("当前尝试裁决").textContent).toBe("证据不足");
  expect(screen.getByText("未取得此方案的断言结果。")).toBeTruthy();
  expect(screen.queryByText("复制补丁")).toBeNull();
  expect(screen.queryByText("missing-ids")).toBeNull();
  await user.click(screen.getByText("验证证据"));
  await user.click(button("下载独立验证证据"));
  await user.click(screen.getByText(/执行日志 ·/));
  await user.click(button("预览执行日志"));
  await screen.findByText("Applied convert-int64");
  await user.click(tab("原理与步骤"));
  expect(screen.getByText("推导依据")).toBeTruthy();
  await user.click(tab("代码改动"));
  await user.click(button("下载方案补丁"));
  await user.click(button("运行文件"));
  await user.click(button("下载复现包"));
  await waitFor(() => expect(zip).toHaveBeenCalledWith(id, run));
  expect(download).toHaveBeenCalledWith(id, "convert-int64.patch");
  expect(download).toHaveBeenCalledWith(id, "convert-int64.txt");
});

it("shows measured evidence and identifies the checks added after a run", async () => {
  const stage = doc.verifications[1].fix_verification;
  stage.assertions = [
    {assertion_id: "system.trigger", passed: true, layer: "system"},
    {assertion_id: "business.1", passed: true, layer: "business", observed: "42", expected: "42",
      rule: {mode: "exploratory", input: "原始样本", basis: "按已确认公式计算"}},
  ];
  doc.verifications[1].conditions.push("Oracle: key (" + "d".repeat(64) + ")");
  stage.supplements = [{version: 1, reason: "从独立日志提取整数", source: summary.report,
    observation: summary.report}];
  publish();
  const user = mount();
  await user.click(await secondAttempt());
  await user.click(screen.getByText(/系统检查 · 1\/1/));
  expect(screen.getByText("系统检查")).toBeTruthy();
  expect(screen.getByText("业务验收")).toBeTruthy();
  expect(screen.getByText("依据 · 按已确认公式计算")).toBeTruthy();
  expect(screen.getByText("运行后补充检查")).toBeTruthy();
  expect(screen.getByText("原始故障消失")).toBeTruthy();
  expect(document.body.textContent).not.toMatch(/system.trigger|business\.1|验证判据标识|d{64}|SHA-256 ·/);
  expect(screen.getByText("从独立日志提取整数")).toBeTruthy();
});

it("distinguishes repeated attempts of one candidate and a failed repair", async () => {
  doc.attempts[1].candidate_id = doc.attempts[0].candidate_id;
  const other = doc.verifications[1];
  other.verdict = "REPRODUCED_UNRESOLVED";
  other.fix_verification.status = "FAILED";
  other.fix_verification.assertions = [
    { assertion_id: "nulls", passed: true },
    { assertion_id: "id-dtype", passed: false, observed: "float64", expected: "Int64" },
  ];
  publish();
  const user = mount();
  await user.click(await screen.findByRole("button", { name: /第 2 次尝试/ }));
  expect(screen.getByText("1 个方案 · 2 次尝试 · 1 次有条件通过")).toBeTruthy();
  expect(screen.getByLabelText("当前尝试裁决").textContent).toBe("已复现，未解决");
  const row = within(screen.getByRole("row", { name: /id-dtype/ }));
  expect(row.getByText("失败")).toBeTruthy();
  expect(row.getByText("Int64").parentElement?.textContent).toBe("预期 Int64");
  expect(within(screen.getByRole("row", { name: /nulls/ })).getByText("无此项")).toBeTruthy();
});

it.each([
  ["NOT_REPRODUCED", "未复现"],
  ["ENVIRONMENT_UNSUPPORTED", "环境不支持"],
] as const)("retains baseline-only results for %s", async (verdict, label) => {
  const v = summary.verification;
  v.verdict = verdict;
  v.attempt_id = null;
  v.fix_verification = { status: "NOT_RUN", assertions: [], artifacts: [] };
  v.baseline_reproduction.status = verdict === "NOT_REPRODUCED" ? "FAILED" : "NOT_RUN";
  v.baseline_reproduction.assertions = [];
  if (verdict === "ENVIRONMENT_UNSUPPORTED") v.environment_setup.status = "FAILED";
  doc.attempts = [];
  doc.verifications = [v];
  summary.reproduction_package = null;
  publish();
  const user = mount();
  await screen.findByText(/本次运行没有方案尝试/);
  expect(screen.queryByRole("tablist")).toBeNull();
  expect(screen.queryByLabelText("方案与尝试")).toBeNull();
  await user.click(button("运行文件"));
  expect(hero().textContent).toContain(label);
  expect(screen.getByText("未提供复现包。")).toBeTruthy();
  expect(screen.queryByRole("combobox")).toBeNull();
  expect(api.plan).not.toHaveBeenCalled();
  expect(button("预览基线日志")).toBeTruthy();
});

it("shows an environment-only fix under the matching attempt", async () => {
  const attempt = doc.attempts.find(a => a.attempt_id === summary.verification.attempt_id)!;
  attempt.patch = null;
  doc.environment_changes = { [attempt.attempt_id]: ["环境变量 APP_MODE  未设置 → fixed"] };
  publish();
  const user = mount();
  expect((await firstAttempt()).textContent).toContain("环境变更 1 项");
  await user.click(tab("环境变更"));
  await screen.findByText("本次记录了环境变更，未提供文件补丁。");
  expect(screen.getByText(/环境变量 APP_MODE/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "预览方案补丁" })).toBeNull();
});

it("shows code and environment changes together without loading the patch before selection", async () => {
  const attempt = doc.attempts[0];
  doc.environment_changes = { [attempt.attempt_id]: ["依赖 libA  1.0 → 2.0"] };
  publish();
  const user = mount();
  expect((await firstAttempt()).textContent).toContain("代码与环境");
  expect(fetch).toHaveBeenCalledTimes(1);
  await user.click(tab("代码与环境"));
  expect(screen.getByText(/依赖 libA/)).toBeTruthy();
  await screen.findByText("复制补丁");
  await user.click(await secondAttempt());
  expect(screen.queryByText(/依赖 libA/)).toBeNull();
  expect(tab("代码改动")).toBeTruthy();
});

it("summarizes failed checks and preserves verdicts without measured values", async () => {
  const result = summary.verification;
  result.verdict = "REPRODUCED_UNRESOLVED";
  result.fix_verification = { status: "FAILED", assertions: [
    { assertion_id: "size", passed: false }, { assertion_id: "shape", passed: true },
  ], detail: "输出尺寸不符合要求。", artifacts: [] };
  result.conditions = ["Image: python:3.12", "Oracle: oracle-1 (" + "a".repeat(64) + ")", "设备须支持浮点运算"];
  doc.verifications = [result];
  doc.attempts.length = 1;
  publish();
  mount();
  await firstAttempt();
  expect(hero().textContent).toContain("2 项独立检查中有 1 项未通过");
  expect((await firstAttempt()).textContent).toContain("1/2 检查未通过");
  expect(screen.getByRole("row", { name: /size/ }).textContent).toContain("失败");
  expect(screen.getByRole("row", { name: /shape/ }).textContent).toContain("通过");
  expect(screen.getByText(/输出尺寸不符合要求/)).toBeTruthy();
  expect(screen.getByText("镜像 · python:3.12")).toBeTruthy();
  expect(screen.queryByText(/Oracle: oracle/)).toBeNull();
  expect(screen.getByText("设备须支持浮点运算")).toBeTruthy();
});

it("reads the offline envelope without inventing a patch or borrowing a stale source", async () => {
  doc.mode = "stub";
  delete doc.task_id;
  delete doc.schema_version;
  delete doc.primary_verification_id;
  doc.attempts = [{ ...doc.attempts[0], patch: null }];
  summary.verification.verdict = "INCONCLUSIVE";
  summary.verification.fix_verification = { status: "NOT_RUN", assertions: [], artifacts: [] };
  doc.verifications = [summary.verification];
  const stale = samplePlan(id);
  stale.reference.version++;
  vi.mocked(api.plan).mockResolvedValue(stale);
  publish();
  const user = mount();
  await screen.findByText("离线模拟");
  expect(screen.getByText("独立验证未运行")).toBeTruthy();
  await user.click(tab("原理与步骤"));
  await screen.findByText("无法确认本次运行的方案来源。");
  await user.click(tab("变更记录"));
  expect(screen.getByText("本次尝试未产出补丁。")).toBeTruthy();
  expect(screen.queryByText("读取 CSV 时指定 nullable Int64")).toBeNull();
});

it.each(["run", "baseline", "primary", "duplicate", "hash", "format", "rule", "supplement", "oversize"])(
  "isolates invalid report details (%s) from the API summary", async (reason) => {
    if (reason === "run") doc.baseline.run_id = "another";
    if (reason === "baseline") doc.baseline.task_id = "another";
    if (reason === "primary") doc.primary_verification_id = "another";
    if (reason === "duplicate") doc.verifications[1].attempt_id = doc.verifications[0].attempt_id;
    if (reason === "rule") Object.assign(doc.verifications[1].fix_verification, {
      assertions: [{ assertion_id: "invalid", passed: false, rule: { input: {} } }],
    });
    if (reason === "supplement") Object.assign(doc.verifications[1].fix_verification, { supplements: [{}] });
    if (reason === "format") Object.assign(doc.verifications[1], { conditions: [{}] });
    publish();
    if (reason === "hash") summary.report.sha256 = "0".repeat(64);
    if (reason === "oversize") summary.report.size_bytes = 2 ** 21 + 1;
    const user = mount();
    await screen.findByText(/报告明细暂不可用/);
    await user.click(button("运行文件"));
    expect(hero().textContent).toContain("有条件验证通过");
    expect(screen.getByText(summary.verification.conditions[0])).toBeTruthy();
    expect(screen.queryByRole("combobox")).toBeNull();
    expect(button("下载原始报告")).toBeTruthy();
    if (reason === "oversize") expect(fetch).not.toHaveBeenCalled();
  },
);

it("streams the scoped ZIP via the browser after checking availability", async () => {
  const click = vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(() => {});
  const fetch = vi.fn().mockResolvedValueOnce(Response.json({ reproduction_package: { available: false } }))
    .mockResolvedValueOnce(Response.json({ reproduction_package: { available: true } }));
  vi.stubGlobal("fetch", fetch);
  await expect(api.downloadPackage(id, run)).rejects.toThrow("复现包不可用");
  expect(click).not.toHaveBeenCalled();
  await api.downloadPackage(id, run);
  expect(fetch).toHaveBeenCalledTimes(2);
  expect(fetch).toHaveBeenLastCalledWith(`/api/tasks/${id}/runs/${run}`, { cache: "no-store" });
  expect(click).toHaveBeenCalledTimes(1);
  const link = click.mock.contexts[0] as unknown as HTMLAnchorElement;
  expect(link.pathname).toBe(`/api/tasks/${id}/runs/${run}/reproduction-package`);
  expect(link.download).toBe("reproduction.zip");
});

it("retains metadata and restores only the failed file or download on retry", async () => {
  const text = files.get("report.json")!;
  files.delete("report.json");
  const zip = vi.spyOn(api, "downloadPackage").mockRejectedValueOnce(new Error("文件不可用")).mockResolvedValue();
  const user = mount();
  await screen.findByText(/报告明细暂不可用/);
  await user.click(button("运行文件"));
  const checksum = screen.getByText("SHA-256 " + summary.report.sha256, { exact: false });
  const details = checksum.closest("details")!;
  expect(details.open).toBe(false);
  await user.click(details.querySelector("summary")!);
  expect(details.open).toBe(true);
  expect(screen.queryByText(/已过期/)).toBeNull();
  files.set("report.json", text);
  await user.click(button("重试"));
  await firstAttempt();
  await user.click(button("下载复现包"));
  await screen.findByText(/复现包下载失败/);
  expect(tab("代码改动")).toBeTruthy();
  await user.click(button("重试"));
  await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
  expect(zip).toHaveBeenCalledTimes(2);
  files.delete("read-int64.patch");
  await user.click(tab("代码改动"));
  await screen.findByText(/HTTP 404/);
  expect(button("下载方案补丁")).toBeTruthy();
  await user.click(tab("结论与验证"));
  expect(screen.getByRole("row", { name: /id-dtype/ }).textContent).toContain("实际 Int64");
});

it("does not request an unpublished file or display a verdict during execution", () => {
  mount({ ...task, status: "EXECUTING" });
  expect(screen.getByText("实验进行中")).toBeTruthy();
  expect(api.report).not.toHaveBeenCalled();
  expect(screen.queryByRole("region", { name: "运行主裁决" })).toBeNull();
});

it("renders no verdict when the report itself is unpublished", async () => {
  vi.mocked(api.report).mockRejectedValue(new ApiRequestError("not_found", 404));
  mount();
  await screen.findByText("报告尚未发布或暂不可用。");
  expect(screen.queryByRole("region", { name: "运行主裁决" })).toBeNull();
  expect(button("重试")).toBeTruthy();
  expect(fetch).not.toHaveBeenCalled();
});
