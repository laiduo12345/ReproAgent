import { useState } from "react";
import { attemptLabels, candidateLabel, runLabel, runNumber } from "./run-labels";
import { RunActions } from "./RunActions";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { ArrowLeft, Ellipsis, FolderOpen } from "lucide-react";
import { Link, useOutletContext, useSearchParams } from "react-router-dom";
import { api, ApiRequestError } from "./api/client";
import { goalReference, type Schema } from "./api/contracts";
import { reportFileQuery, reportQuery } from "./api/execution-artifacts";
import { RunResourcePanel } from "./RunResources";
import { archivedAttempts, frozenOracle, frozenPackage, matchingPlan, reportDetails, sameVersion } from "./api/report";
import { RunBill } from "./Billing";
import { Button, EmptyState, ErrorNotice, Skeleton, StatusBadge, verdictDescriptions, verdictLabels } from "./components";
import { AttemptDetails, AttemptList, ReportText } from "./ReportResults";
import { ArchivedFiles, ArchiveNotice, FileList, ReportFile } from "./ReportFile";
import { FrozenCriteria, RunComparison } from "./RunComparison";
import { VerificationChecks } from "./VerificationChecks";

type Task = Schema["TaskDetail"];
type Report = Schema["ReportResponse"];

function useArchivedRun(taskId: string, runId: string | null | undefined, entry?: Schema["RunSummary"]) {
  return useQuery({
    queryKey: ["run", taskId, runId, entry?.updated_at, entry?.package_version],
    queryFn: async ({ signal }) => {
      const item = await api.run(taskId, runId!, signal);
      if (item.task_id !== taskId || item.run_id !== runId ||
          (entry?.package_version && !sameVersion(item.package_version, entry.package_version))) {
        throw new Error("运行与任务或资料包不匹配。");
      }
      return item;
    },
    enabled: !!runId, retry: false, gcTime: 0,
  });
}

export function ReportWorkspace() {
  const task = useOutletContext<Task>();
  const [params, setParams] = useSearchParams();
  const [panel, setPanel] = useState<"actions" | "files" | null>(null);
  const selection = params.get("run");
  const runId = selection || task.latest_run_id;
  const history = useQuery({
    queryKey: ["runs", task.id, task.latest_run_id, task.status],
    queryFn: ({ signal }) => api.runs(task.id, signal),
    placeholderData: keepPreviousData,
    retry: false,
  });
  const runs = (history.data ?? []).filter(item => item.task_id === task.id);
  const runStatus = (item: Schema["RunSummary"]) =>
    task.status === "CANCELLING" && item.run_id === task.latest_run_id ? "等待停止" : runLabels[item.status];
  const active = runs.find((item) => item.run_id === runId);
  const archived = useArchivedRun(task.id, history.isPending ? null : selection || (active?.report || active?.status === "FAILED" ? runId : null), active);
  const selected = archived.isSuccess ? archived.data : undefined;
  const others = runs.filter(item => item.run_id !== runId && item.verdict);
  const compareId = params.get("compare");
  const other = others.find(item => item.run_id === compareId);
  const comparison = useArchivedRun(task.id, other?.run_id, other);
  const analysis = useQuery({
    queryKey: ["research-outcome", task.id, task.revision],
    queryFn: () => api.researchOutcome(task.id),
    enabled: task.research_status === "analyzed",
  });
  const versions = useQuery({
    queryKey: ["research-versions", task.id, task.revision],
    queryFn: () => api.researchVersions(task.id),
    enabled: !!selected?.package_version,
    retry: false,
  });
  function selectRun(value: string, compare = compareId) {
    if ((value || task.latest_run_id) !== runId || compare !== compareId) setPanel(null);
    const next = new URLSearchParams(params);
    if (value) next.set("run", value);
    else next.delete("run");
    if (compare && compare !== (value || task.latest_run_id)) next.set("compare", compare);
    else next.delete("compare");
    setParams(next);
  }
  const executing = selection
    ? !!selected && ["RUNNING", "QUEUED", "PROVISIONING"].includes(selected.status)
    : task.status === "EXECUTING";
  const summary = useQuery({
    ...reportQuery(task.id, runId ?? ""),
    // TaskLayout refreshes an active run. The execution page can already have
    // fetched this report from report.ready before the terminal event arrives.
    enabled: !!runId && !executing && (!selection || !!selected) && !compareId,
  });
  function content() {
    if (selection && archived.isError) {
      return <ErrorNotice message="无法读取所选运行，请核对任务和运行记录。" retry={() => void archived.refetch()} />;
    }
    if ((history.isPending && !executing) || archived.isLoading) return <Skeleton />;
    if (!runId) return <EmptyState title="任务尚无运行记录">完成实验后可在此查看报告。</EmptyState>;
    if (compareId) {
      if (history.isPending || comparison.isLoading) return <Skeleton />;
      if (!other || !selected || !comparison.isSuccess) {
        return <ErrorNotice message="无法核对这两次运行，请重新选择。" retry={other ? () => void comparison.refetch() : undefined} />;
      }
      return <RunComparison key={JSON.stringify([runId, compareId])} task={task}
        left={selected} right={comparison.data} runs={runs} versions={versions.data} />;
    }
    if (executing && !summary.data) {
      return <EmptyState title="实验进行中">报告发布后将自动显示，可返回执行记录查看实时日志。</EmptyState>;
    }
    if (selected?.resources?.stop && !selected.report) return <RunResourcePanel data={selected.resources} />;
    if (summary.isPending) return <Skeleton />;
    if (summary.isError) {
      const unpublished = summary.error instanceof ApiRequestError && summary.error.status === 404;
      return <>
        {selected?.resources && <RunResourcePanel data={selected.resources} />}
        <ErrorNotice message={unpublished ? "报告尚未发布或暂不可用。" : summary.error.message}
          retry={() => void summary.refetch()} />
        {active && <RunBill key={runId} task={task} runId={runId} />}
      </>;
    }
    return <ArchivedFiles value={selected?.artifacts ?? []}>
      <RunReport key={runId + ":" + summary.data.report.sha256} task={task} archive={selected}
        versions={versions.data} report={summary.data} runName={runNumber(runId, runs)} filesOpen={panel === "files"} />
    </ArchivedFiles>;
  }
  const hasReport = !compareId && summary.isSuccess && (!selection || !!selected);
  return (
    <div className={"@container/report mx-auto space-y-4 text-xs text-ink [overflow-wrap:anywhere]" +
      (compareId ? "" : " max-w-[960px]")}>
      <div className="flex flex-wrap items-center gap-2 border-b border-border pb-3">
        <Link aria-label="返回执行记录" title="返回执行记录"
          className="inline-flex h-8 items-center gap-1 pr-1 text-ink-secondary hover:text-ink"
          to={"/tasks/" + encodeURIComponent(task.id) + "/execution"}>
          <ArrowLeft className="size-4" /><span className="hidden @min-[540px]/report:inline">返回执行记录</span>
        </Link>
        {(runs.length > 0 || selection) && (
          <select aria-label="运行记录" className="h-8 min-w-0 max-w-48 flex-1 rounded-lg border border-border-strong bg-surface px-2"
            value={selection ?? ""} onChange={event => selectRun(event.target.value, null)}>
            <option value="">跟随最新运行{task.latest_run_id && runs.length > 0 && " · " + runNumber(task.latest_run_id, runs)}</option>
            {selection && !active && <option value={selection}>所选运行</option>}
            {runs.map((item) =>
              <option key={item.run_id} value={item.run_id}>
                {runLabel(item, runs)} · {item.verdict ? verdictLabels[item.verdict] : runStatus(item)}
              </option>)}
          </select>
        )}
        {((active?.verdict && others.length > 0) || compareId) && (
          <select aria-label="并排对比" className="order-last h-8 w-full min-w-0 rounded-lg border border-border-strong bg-surface px-2 @min-[610px]/report:order-none @min-[610px]/report:max-w-44 @min-[610px]/report:flex-1"
            value={compareId ?? ""} onChange={event => selectRun(runId ?? "", event.target.value)}>
            <option value="">并排对比</option>
            {compareId && !other && <option value={compareId}>对比运行不可用</option>}
            {others.map(item => <option key={item.run_id} value={item.run_id}>
              {runLabel(item, runs)} · {verdictLabels[item.verdict!]}
            </option>)}
          </select>
        )}
        <div className="ml-auto flex items-center gap-2">
          {active && <button type="button" aria-label="运行操作" title="运行操作" aria-expanded={panel === "actions"}
            className="inline-flex h-8 items-center gap-1 rounded-lg px-2 text-ink-secondary hover:bg-hover hover:text-ink aria-expanded:bg-elevated"
            onClick={() => setPanel(panel === "actions" ? null : "actions")}>
            <Ellipsis className="size-4" /><span className="hidden @min-[480px]/report:inline">运行操作</span>
          </button>}
          {hasReport && <Button variant="primary" size="sm" aria-expanded={panel === "files"}
            onClick={() => setPanel(panel === "files" ? null : "files")}>
            <FolderOpen className="size-3.5" />运行文件
          </Button>}
        </div>
      </div>
      {active && <div hidden={panel !== "actions"} className="rounded-xl border border-border bg-surface p-4">
        <p className="text-ink-secondary">{runStatus(active)} · 已选方案 {active.selected_candidate_ids.map(id =>
          candidateLabel(id, selected?.candidates ?? [], active.selected_candidate_ids)).join("、") || "未记录"}</p>
        <RunActions key={task.id + ":" + active.run_id} task={task} run={active}
          pinRun={() => { if (!selection) selectRun(active.run_id); }} />
      </div>}
      {selected && !compareId && <ArchiveNotice run={selected} oracle={frozenOracle(selected, versions.data)} />}
      {analysis.data?.status === "analyzed" && analysis.data.source_execution?.run_id === runId &&
        <section className="rounded-xl border border-border bg-surface p-4 text-sm leading-6">
          <h3 className="font-medium">执行失败分析</h3>
          {analysis.data.warnings.map((text, i) => <p key={i}>{text}</p>)}
          <Link className="text-indigo-200 hover:underline" to={"/tasks/"+encodeURIComponent(task.id)+"/research"}>
            继续研究对话
          </Link>
        </section>}
      {!selection && archived.isError && <ErrorNotice message="归档证据暂不可用，仍可查看本次报告。" retry={() => void archived.refetch()} />}
      {history.isError && <ErrorNotice message="运行列表暂不可用。" retry={() => void history.refetch()} />}
      {versions.isError && <ErrorNotice message="无法读取冻结判据。" retry={() => void versions.refetch()} />}
      {content()}
    </div>
  );
}

const runLabels: Record<Schema["RunStatus"], string> = {
  QUEUED: "排队中", PROVISIONING: "准备环境", RUNNING: "运行中", FINISHED: "已完成", FAILED: "失败", CANCELLED: "运行已撤销",
};

function RunReport({ task, report, archive, versions, runName, filesOpen }: {
  runName: string; filesOpen: boolean;
  task: Task; report: Report; archive?: Schema["RunDetail"]; versions?: Schema["ResearchVersions"];
}) {
  const frozen = archive ? archive.package_version : task.package_version;
  const id = task.id;
  const primary = report.verification;
  const removed = archive?.report?.available === false;
  const details = useQuery({
    ...reportFileQuery(id, report.run_id, report.report),
    enabled: !removed,
    select: (file) => reportDetails(file, primary, frozen),
  });
  const data = !removed && details.isSuccess ? details.data : undefined;
  const rows = data?.rows ?? (removed ? archivedAttempts(archive) : []);
  const draft = useQuery({
    queryKey: ["plan", id],
    queryFn: () => api.plan(id),
    enabled: !archive && rows.length > 0,
    retry: false,
  });
  const fallbackPlan = !archive && draft.isSuccess ? matchingPlan(task, draft.data) : undefined;
  const plan = archive ?? fallbackPlan;
  const [selection, setSelection] = useState(primary.attempt_id);
  const main = rows.find((a) => a.attemptId === primary.attempt_id);
  const current = rows.find((a) => a.attemptId === selection) ?? main;
  const changes = current && data?.changes.get(current.attemptId);
  const labels = attemptLabels(rows, plan?.candidates ?? [], true);
  const candidate = plan?.candidates.find((c) => c.candidate_id === current?.candidateId);
  const runFiles = report.artifacts.filter((f) =>
    f.artifact_id !== report.report.artifact_id &&
    f.artifact_id !== report.reproduction_package?.artifact_id &&
    !data?.baselineLogs.some((log) => log.artifact_id === f.artifact_id) &&
    !rows.some((row) => row.artifact?.artifact_id === f.artifact_id ||
      row.logs.some((log) => log.artifact_id === f.artifact_id))
  );

  const pkg = archive && frozenPackage(archive, versions);
  const goal = archive && versions?.goals.find(item => item.task_id === id &&
    sameVersion(goalReference(item), archive.goal_version ?? pkg?.goal_version));
  const problem = pkg ?? fallbackPlan;
  const observed = problem?.observed_behavior || goal?.observed_behavior.value;
  const expected = problem?.expected_behavior || goal?.expected_behavior.value;
  const title = goal?.goal.value?.trim() || task.title || "验证报告";
  const mainLabel = main && labels.get(main.attemptId);
  const inconclusive = rows.filter(row => row !== main && row.result.verdict === "INCONCLUSIVE").length;

  return (
    <>
      {filesOpen && <section aria-label="运行文件" className="divide-y divide-border rounded-xl border border-border bg-surface p-4">
        {report.reproduction_package ? (
          <ReportFile taskId={id} name="复现包" packageRun={report.run_id} file={report.reproduction_package} />
        ) : <p className="pb-3 text-ink-secondary">未提供复现包。</p>}
        <ReportFile taskId={id} name="原始报告" file={report.report} />
        <FileList taskId={id} name="基线日志" files={data?.baselineLogs ?? []} />
        <FileList taskId={id} name="运行工件" files={runFiles} />
      </section>}
      <section aria-label="运行主裁决" className="space-y-3">
        <div className="flex flex-wrap items-center gap-x-3 gap-y-2 text-ink-secondary">
          <StatusBadge status={primary.verdict} size="md" />
          {data?.stub && <span className="text-amber-200">离线模拟</span>}
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 empty:hidden">
            {archive && <span>{runName}</span>}
            {frozen && <span>资料包 v{frozen.version}</span>}
            {archive && <time dateTime={archive.created_at}>
              {new Date(archive.created_at).toLocaleString("zh-CN", { dateStyle: "medium", timeStyle: "short" })}
            </time>}
          </div>
          {!primary.attempt_id && <span>仅基线</span>}
        </div>
        <div className="space-y-1.5">
          <h2 className="text-lg leading-snug font-bold tracking-tight @min-[540px]/report:text-[22px]">
            <ReportText text={title} />
          </h2>
          <p className="text-[13px] leading-6 text-slate-200">
            {data?.stub ? "本次离线运行未执行真实验证，无法确认修复效果。" : <>
              {mainLabel && <>「<ReportText text={mainLabel} />」</>}
              {resultSummary(primary)}
              {main && inconclusive > 0 && `另有 ${inconclusive} 次尝试证据不足。`}
            </>}
          </p>
        </div>
        {(observed || expected) && <dl className="grid gap-3 rounded-xl border border-border bg-surface px-4 py-3.5 @min-[540px]/report:grid-cols-2 @min-[540px]/report:gap-6">
          <div>
            <dt className="mb-1 text-rose-300">原问题</dt>
            <dd className="whitespace-pre-wrap text-[13px] leading-relaxed"><ReportText text={observed || "未记录"} /></dd>
          </div>
          <div>
            <dt className="mb-1 text-emerald-300">目标状态</dt>
            <dd className="whitespace-pre-wrap text-[13px] leading-relaxed"><ReportText text={expected || "未记录"} /></dd>
          </div>
        </dl>}
        {archive?.resources?.stop && <RunResourcePanel data={archive.resources} />}
        {archive && <FrozenCriteria run={archive} versions={versions} goal={goal} />}
      </section>
      {removed ? <p className="text-amber-200">原始报告不可用，以下展示归档摘要与保留的验证记录。</p>
        : details.isPending && <p className="text-ink-secondary">正在读取报告明细…</p>}
      {!removed && details.isError && (
        <ErrorNotice message={"报告明细暂不可用，已保留主裁决摘要。" + details.error.message}
          retry={() => void details.refetch()} />
      )}
      {rows.length > 0 && <AttemptList rows={rows} labels={labels} changes={data?.changes}
        primary={primary} selected={current?.attemptId} onSelect={setSelection} />}
      {current ? (
        <AttemptDetails key={current.attemptId} taskId={id} attempt={current} title={labels.get(current.attemptId)!}
          candidate={candidate} sources={plan?.source_evidence} changes={changes}
          pending={!archive && draft.isPending}
          error={!archive && draft.isError && <ErrorNotice message={draft.error.message} retry={() => void draft.refetch()} />} />
      ) : (
        <section className="space-y-3 rounded-xl border border-border bg-surface p-4">
          <h3 className="text-sm font-semibold">{primary.attempt_id ? "主裁决验证结果" : "基线验证结果"}</h3>
          {!primary.attempt_id && <p className="text-ink-secondary">本次运行没有方案尝试。</p>}
          <VerificationChecks taskId={id} result={primary} />
        </section>
      )}
      {archive?.resources && !archive.resources.stop && <RunResourcePanel data={archive.resources} />}
      {archive && <RunBill task={task} runId={report.run_id} />}
    </>
  );
}

function resultSummary(result: Schema["VerificationResult"]) {
  const checks = result.fix_verification.assertions;
  const failed = checks.filter(check => !check.passed).length;
  if (result.verdict === "VERIFIED_CONDITIONAL" && checks.length && !failed) {
    return checks.length === 1 ? "通过了本次记录的 1 项独立检查。" : `在本次验证范围内通过了全部 ${checks.length} 项独立检查。`;
  }
  if (result.verdict === "REPRODUCED_UNRESOLVED") {
    return failed ? `已复现原故障，${checks.length} 项独立检查中有 ${failed} 项未通过。`
      : "已复现原故障，尚未验证修复成功。";
  }
  if (result.verdict === "INCONCLUSIVE" && result.attempt_id && !checks.length) {
    return "缺少独立验证的断言结果，无法确认修复效果。";
  }
  return verdictDescriptions[result.verdict];
}
