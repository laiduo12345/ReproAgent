// @vitest-environment jsdom
import { createHash, webcrypto } from "node:crypto";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { MemoryRouter, Outlet, Route, Routes } from "react-router-dom";
import { api, ApiRequestError } from "./api/client";
import type { Schema } from "./api/contracts";
import { createdAt, samplePlan, sampleVersion } from "./mocks/pandas";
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
  expect(selector.textContent).not.toContain(run);
  expect(screen.getByText(/1 个工件暂不可用/)).toBeTruthy();
  await user.click(button("下载复现包"));
  expect(zip).toHaveBeenCalledWith(id, run);
  await user.selectOptions(selector, "");
  await screen.findByText("实验进行中");
  expect(screen.queryByText("冻结来源")).toBeNull();
  expect(screen.queryByRole("region", { name: "运行主裁决" })).toBeNull();
});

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
  await screen.findByText("读取 CSV 时指定 nullable Int64");
  expect(screen.getByRole("link", { name: /pandas.read_csv.html/ })).toBeTruthy();
  const selector = screen.getByRole("combobox", { name: "方案与尝试" });
  expect((selector as HTMLSelectElement).value).toBe("run20-attempt");
  const row = within(screen.getByRole("row", { name: /id-dtype/ }));
  expect(row.getByText("观察到故障")).toBeTruthy();
  expect(row.getByText("预期 float64")).toBeTruthy();
  expect(row.getByText("实际 Int64")).toBeTruthy();
  expect(within(screen.getByRole("row", { name: /missing-ids/ })).getByText("无此项")).toBeTruthy();
  await user.click(button("下载独立验证 · id-dtype"));
  await waitFor(() => expect(download).toHaveBeenCalledWith(id, "read-int64.txt"));
  await user.click(button("预览方案补丁"));
  await screen.findByText("复制补丁");
  await user.selectOptions(selector, "run20-attempt-2");
  expect(hero().textContent).toContain("有条件验证通过");
  expect(hero().textContent).toContain("读取 CSV 时指定 nullable Int64 · 第 1 次尝试");
  expect(selector.textContent).not.toContain("run20-attempt");
  expect(screen.getByLabelText("当前尝试裁决").textContent).toBe("证据不足");
  expect(screen.getByText(/推导依据/)).toBeTruthy();
  expect(screen.getByText("未取得此方案的断言结果。")).toBeTruthy();
  expect(screen.queryByText("复制补丁")).toBeNull();
  expect(screen.queryByText("missing-ids")).toBeNull();
  await user.click(button("预览执行日志"));
  await screen.findByText("Applied convert-int64");
  await user.click(button("下载方案补丁"));
  await user.click(button("下载独立验证证据"));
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
  stage.supplements = [{version: 1, reason: "从独立日志提取整数", source: summary.report,
    observation: summary.report}];
  publish();
  const user = mount();
  await user.selectOptions(await screen.findByRole("combobox"), "run20-attempt-2");
  expect(screen.getByText("系统检查")).toBeTruthy();
  expect(screen.getByText("业务验收")).toBeTruthy();
  expect(screen.getByText("依据 · 按已确认公式计算")).toBeTruthy();
  expect(screen.getByText("运行后补充检查")).toBeTruthy();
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
  await user.selectOptions(await screen.findByRole("combobox"), "run20-attempt-2");
  expect(screen.getByText("已复现，未解决")).toBeTruthy();
  const row = within(screen.getByRole("row", { name: /id-dtype/ }));
  expect(row.getByText("失败")).toBeTruthy();
  expect(row.getByText("预期 Int64")).toBeTruthy();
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
  mount();
  await screen.findByText(/本次运行没有方案尝试/);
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
  mount();
  await screen.findByText("本次变更不涉及文件补丁，详见依赖与环境变量变更。");
  expect(screen.getByText(/环境变量 APP_MODE/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: "预览方案补丁" })).toBeNull();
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
  mount();
  await screen.findByText("离线模拟");
  await screen.findByText("无法确认本次运行的方案来源。");
  expect(screen.getByText("本次尝试未产出补丁。")).toBeTruthy();
  expect(screen.getByText("未运行")).toBeTruthy();
  expect(screen.queryByText("读取 CSV 时指定 nullable Int64")).toBeNull();
});

it.each(["run", "baseline", "primary", "duplicate", "hash", "format", "oversize"])(
  "isolates invalid report details (%s) from the API summary", async (reason) => {
    if (reason === "run") doc.baseline.run_id = "another";
    if (reason === "baseline") doc.baseline.task_id = "another";
    if (reason === "primary") doc.primary_verification_id = "another";
    if (reason === "duplicate") doc.verifications[1].attempt_id = doc.verifications[0].attempt_id;
    if (reason === "format") Object.assign(doc.verifications[1], { conditions: [{}] });
    publish();
    if (reason === "hash") summary.report.sha256 = "0".repeat(64);
    if (reason === "oversize") summary.report.size_bytes = 2 ** 21 + 1;
    mount();
    await screen.findByText(/报告明细暂不可用/);
    expect(hero().textContent).toContain("有条件验证通过");
    expect(screen.getByText(summary.verification.conditions[0])).toBeTruthy();
    expect(screen.queryByRole("combobox")).toBeNull();
    expect(button("下载原始报告")).toBeTruthy();
    if (reason === "oversize") expect(fetch).not.toHaveBeenCalled();
  },
);

it("retains metadata and restores only the failed file or download on retry", async () => {
  const text = files.get("report.json")!;
  files.delete("report.json");
  const zip = vi.spyOn(api, "downloadPackage").mockRejectedValueOnce(new Error("文件不可用")).mockResolvedValue();
  const user = mount();
  await screen.findByText(/报告明细暂不可用/);
  const checksum = screen.getByText("SHA-256 " + summary.report.sha256, { exact: false });
  const details = checksum.closest("details")!;
  expect(details.open).toBe(false);
  await user.click(details.querySelector("summary")!);
  expect(details.open).toBe(true);
  expect(screen.queryByText(/已过期/)).toBeNull();
  files.set("report.json", text);
  await user.click(button("重试"));
  await screen.findByText("读取 CSV 时指定 nullable Int64");
  await user.click(button("下载复现包"));
  await screen.findByText(/复现包下载失败/);
  expect(button("预览方案补丁")).toBeTruthy();
  await user.click(button("重试"));
  await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
  expect(zip).toHaveBeenCalledTimes(2);
  files.delete("read-int64.patch");
  await user.click(button("预览方案补丁"));
  await screen.findByText(/HTTP 404/);
  expect(button("下载方案补丁")).toBeTruthy();
  expect(screen.getByText("实际 Int64")).toBeTruthy();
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
