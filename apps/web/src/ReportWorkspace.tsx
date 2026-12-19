import { useState } from "react";
import { attemptLabels, candidateLabel, runLabel, runNumber } from "./run-labels";
import { RunActions } from "./RunActions";
import { keepPreviousData, useQuery } from "@tanstack/react-query";
import { ArrowLeft, Archive, FlaskConical } from "lucide-react";
import { Link, useOutletContext, useSearchParams } from "react-router-dom";
import { api, ApiRequestError } from "./api/client";
import type { Schema } from "./api/contracts";
import { reportFileQuery, reportQuery } from "./api/execution-artifacts";
import { archivedAttempts, frozenOracle, matchingPlan, reportDetails, sameVersion } from "./api/report";
import { RunBill } from "./Billing";
import { EmptyState, ErrorNotice, Panel, Skeleton, StatusBadge, VersionTag,
  statusTone, verdictDescriptions, verdictLabels } from "./components";
import { EvidenceExcerpt } from "./ResearchEvidence";
import { ArchivedFiles, ArchiveNotice, FileList, ReportFile } from "./ReportFile";
import { FrozenCriteria, RunComparison } from "./RunComparison";
import { VerificationChecks } from "./VerificationChecks";

type Task = Schema["TaskDetail"];
type Report = Schema["ReportResponse"];
const heroColors = {
  success: "border-l-emerald-400 bg-emerald-500/5",
  danger: "border-l-rose-400 bg-rose-500/5",
  warning: "border-l-amber-400 bg-amber-500/5",
  info: "border-l-indigo-400 bg-indigo-500/5",
  neutral: "border-l-slate-400 bg-slate-500/5",
};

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
  const archived = useArchivedRun(task.id, history.isPending ? null : selection || (active?.report ? runId : null), active);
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
    if (summary.isPending) return <Skeleton />;
    if (summary.isError) {
      const unpublished = summary.error instanceof ApiRequestError && summary.error.status === 404;
      return <>
        <ErrorNotice message={unpublished ? "报告尚未发布或暂不可用。" : summary.error.message}
          retry={() => void summary.refetch()} />
        {active && <RunBill key={runId} task={task} runId={runId} />}
      </>;
    }
    return <ArchivedFiles value={selected?.artifacts ?? []}>
      <RunReport key={runId + ":" + summary.data.report.sha256} task={task} archive={selected}
        versions={versions.data} report={summary.data} />
    </ArchivedFiles>;
  }
  return (
    <div className="space-y-4 text-ink [overflow-wrap:anywhere]">
      <Link className="inline-flex items-center gap-1 text-xs text-ink-secondary hover:text-ink"
        to={"/tasks/" + encodeURIComponent(task.id) + "/execution"}>
        <ArrowLeft className="size-3.5" />返回执行记录
      </Link>
      {analysis.data?.status === "analyzed" && analysis.data.source_execution?.run_id === runId &&
        <section className="rounded-xl border border-border bg-surface p-4 text-sm leading-6">
          <h3 className="font-medium">执行失败分析</h3>
          {analysis.data.warnings.map((text, i) => <p key={i}>{text}</p>)}
          <Link className="text-indigo-200 hover:underline" to={"/tasks/"+encodeURIComponent(task.id)+"/research"}>
            继续研究对话
          </Link>
        </section>}
      {(runs.length > 0 || selection) && (
        <div className="rounded-xl border border-border bg-surface p-3 text-xs">
          <label className="flex items-center gap-3">
            <span className="shrink-0 text-ink-secondary">运行记录</span>
            <select className="min-w-0 flex-1 rounded-lg border border-border-strong bg-canvas p-2"
              value={selection ?? ""} onChange={event => selectRun(event.target.value, null)}>
              <option value="">跟随最新运行{task.latest_run_id && runs.length > 0 && " · " + runNumber(task.latest_run_id, runs)}</option>
              {selection && !active && <option value={selection}>所选运行</option>}
              {runs.map((item) =>
                <option key={item.run_id} value={item.run_id}>
                  {runLabel(item, runs)} · {item.verdict ? verdictLabels[item.verdict] : runStatus(item)}
                </option>)}
            </select>
          </label>
          {selected && <p className="mt-2 text-ink-secondary">
            {runStatus(selected)} · 已选方案 {selected.selected_candidate_ids.map(id =>
              candidateLabel(id, selected.candidates, selected.selected_candidate_ids)).join("、") || "未记录"}
          </p>}
          {((active?.verdict && others.length > 0) || compareId) && (
            <label className="mt-2 flex items-center gap-3">
              <span className="shrink-0 text-ink-secondary">并排对比</span>
              <select className="min-w-0 flex-1 rounded-lg border border-border-strong bg-canvas p-2"
                value={compareId ?? ""} onChange={event => selectRun(runId ?? "", event.target.value)}>
                <option value="">仅看所选运行</option>
                {compareId && !other && <option value={compareId}>对比运行不可用</option>}
                {others.map(item => <option key={item.run_id} value={item.run_id}>
                  {runLabel(item, runs)} · {verdictLabels[item.verdict!]}
                </option>)}
              </select>
            </label>
          )}
          {active && <RunActions key={task.id + ":" + active.run_id} task={task} run={active}
            pinRun={() => { if (!selection) selectRun(active.run_id); }} />}
          {selected && !compareId && <ArchiveNotice run={selected} oracle={frozenOracle(selected, versions.data)} />}
        </div>
      )}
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

function RunReport({ task, report, archive, versions }: {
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
  const plan = archive ?? (draft.isSuccess ? matchingPlan(task, draft.data) : undefined);
  const [selection, setSelection] = useState(primary.attempt_id);
  const main = rows.find((a) => a.attemptId === primary.attempt_id);
  const current = rows.find((a) => a.attemptId === selection) ?? main;
  const result = current?.result ?? primary;
  const changes = current && data?.changes.get(current.attemptId);
  const labels = attemptLabels(rows, plan?.candidates ?? []);
  const candidate = plan?.candidates.find((c) => c.candidate_id === current?.candidateId);
  const runFiles = report.artifacts.filter((f) =>
    f.artifact_id !== report.report.artifact_id &&
    f.artifact_id !== report.reproduction_package?.artifact_id &&
    !data?.baselineLogs.some((log) => log.artifact_id === f.artifact_id) &&
    !rows.some((row) => row.artifact?.artifact_id === f.artifact_id ||
      row.logs.some((log) => log.artifact_id === f.artifact_id))
  );

  return (
    <>
      <section aria-label="运行主裁决" className={
        "space-y-2 rounded-xl border border-border border-l-4 p-4 sm:p-5 " +
        heroColors[statusTone(primary.verdict)]
      }>
        <div className="flex flex-wrap items-center gap-2 text-xs text-ink-secondary">
          <h2 className="mr-1 text-base font-semibold text-ink">验证报告</h2>
          <StatusBadge status={primary.verdict} size="md" />
          {data?.stub && <span className="text-amber-200">离线模拟</span>}
          {frozen && <VersionTag version={frozen.version} prefix="资料包 v" frozen />}
        </div>
        <p className="text-sm leading-relaxed">
          {data?.stub ? "本次离线运行未执行真实验证，无法确认修复效果。" : verdictDescriptions[primary.verdict]}
        </p>
        <p className="text-xs text-ink-secondary">
          {archive && <time dateTime={archive.created_at}>{new Date(archive.created_at).toLocaleString()} · </time>}
          {main ? "主裁决来自 " + labels.get(main.attemptId) : primary.attempt_id ? "方案信息暂不可用" : "仅基线"}
        </p>
        {archive && <FrozenCriteria run={archive} versions={versions} />}
      </section>
      {removed ? <p className="text-xs text-amber-200">原始报告不可用，以下展示归档摘要与保留的验证记录。</p>
        : details.isPending && <p className="text-xs text-ink-secondary">正在读取报告明细…</p>}
      {!removed && details.isError && (
        <ErrorNotice message={"报告明细暂不可用，已保留主裁决摘要。" + details.error.message}
          retry={() => void details.refetch()} />
      )}
      {data && !rows.length && (
        <p className="text-xs text-ink-secondary">本次运行没有方案尝试，以下为基线验证结果。</p>
      )}
      {rows.length > 1 && (
        <div className="flex flex-wrap items-center gap-3">
          <label className="flex min-w-0 basis-full flex-col items-stretch gap-2 text-xs sm:flex-1 sm:flex-row sm:items-center">
            <span className="shrink-0 text-ink-secondary">方案与尝试</span>
            <select className="min-w-0 max-w-xl sm:flex-1 rounded-lg border border-border-strong bg-surface p-2.5"
              value={current?.attemptId} onChange={(e) => setSelection(e.target.value)}>
              {rows.map((a) => (
                <option value={a.attemptId} key={a.attemptId}>
                  {a === main ? "主裁决 · " : ""}{labels.get(a.attemptId)} · {verdictLabels[a.result.verdict]}
                </option>
              ))}
            </select>
          </label>
          <output aria-label="当前尝试裁决"><StatusBadge status={result.verdict} /></output>
        </div>
      )}
      <div className="grid grid-cols-1 items-start gap-4 lg:grid-cols-[minmax(0,1.35fr)_minmax(0,1fr)]">
        <div key={current?.attemptId} className="min-w-0 space-y-4">
          {current && (
            <Panel title="方案来源" icon={<FlaskConical className="size-4" />}>
              <h3 className="text-sm font-medium">{candidateLabel(current.candidateId, plan?.candidates ?? [],
                [...new Set(rows.map(row => row.candidateId))])}</h3>
              <div className="mt-3 space-y-2 text-xs leading-relaxed text-ink-secondary">
                {!archive && draft.isPending ? "正在核对来源…" : !candidate ? (
                  <p>无法确认本次运行的方案来源。</p>
                ) : (
                  <>
                    {candidate.derivation && <p>推导依据 · {candidate.derivation}</p>}
                    {candidate.evidence_ids.map((key) => {
                      const source = plan?.source_evidence.find((s) => s.evidence_id === key);
                      return source ? <EvidenceExcerpt key={key} source={source} />
                        : <p key={key}>无法确认该引用</p>;
                    })}
                    {!candidate.derivation && !candidate.evidence_ids.length && "未提供来源说明。"}
                  </>
                )}
                {!archive && draft.isError && <ErrorNotice message={draft.error.message} retry={() => void draft.refetch()} />}
              </div>
            </Panel>
          )}
          {changes && (
            <Panel title="依赖与环境变量变更">
              {changes.length ? (
                <ul className="space-y-1 break-all font-mono text-xs">
                  {changes.map(line => <li key={line}>{line}</li>)}
                </ul>
              ) : <p className="text-xs text-ink-secondary">依赖和环境变量与原始环境一致。</p>}
            </Panel>
          )}
          <VerificationChecks taskId={id} result={result} />
        </div>
        <div className="min-w-0 space-y-4">
          <Panel title="适用范围" accentBar>
            <div className="space-y-3 text-xs leading-relaxed">
              <Bounds title="适用条件" lines={result.conditions} />
              <Bounds title="未验证范围" lines={result.unverified_boundaries} />
            </div>
          </Panel>
          {current && (
            <Panel key={current.attemptId} title="执行日志与补丁">
              <div className="divide-y divide-border">
                <FileList taskId={id} name="执行日志" files={current.logs} />
                {current.artifact ? (
                  <ReportFile taskId={id} name="方案补丁" file={current.artifact} patch />
                ) : current.error ? <ErrorNotice message={current.error} />
                  : <p className="pt-1 text-xs text-ink-secondary">{changes?.length ? "本次变更不涉及文件补丁，详见依赖与环境变量变更。" : "本次尝试未产出补丁。"}</p>}
              </div>
            </Panel>
          )}
          <Panel title="本次运行的文件" icon={<Archive className="size-4" />}>
            <div className="divide-y divide-border">
              {report.reproduction_package ? (
                <ReportFile taskId={id} name="复现包" packageRun={report.run_id} file={report.reproduction_package} />
              ) : <p className="pb-3 text-xs text-ink-secondary">未提供复现包。</p>}
              <ReportFile taskId={id} name="原始报告" file={report.report} />
              <FileList taskId={id} name="基线日志" files={data?.baselineLogs ?? []} />
              <FileList taskId={id} name="运行工件" files={runFiles} />
            </div>
          </Panel>
        </div>
      </div>
      {archive && <RunBill task={task} runId={report.run_id} />}
    </>
  );
}

function Bounds({ title, lines }: { title: string; lines: string[] }) {
  return (
    <div>
      <h3 className="mb-1 font-medium text-ink">{title}</h3>
      <ul className="space-y-1 text-ink-secondary">
        {lines.length ? lines.map((line, i) => <li key={i}>{line}</li>) : <li>未提供</li>}
      </ul>
    </div>
  );
}
