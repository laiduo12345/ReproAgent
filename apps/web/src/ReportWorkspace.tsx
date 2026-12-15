import { useState } from "react";
import { RunActions } from "./RunActions";
import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, Archive, FlaskConical } from "lucide-react";
import { Link, useOutletContext, useSearchParams } from "react-router-dom";
import { api, ApiRequestError } from "./api/client";
import type { Schema } from "./api/contracts";
import { reportFileQuery, reportQuery } from "./api/execution-artifacts";
import { matchingPlan, reportDetails } from "./api/report";
import { EmptyState, ErrorNotice, Panel, Skeleton, StatusBadge, VersionTag,
  statusTone, verdictDescriptions, verdictLabels } from "./components";
import { EvidenceExcerpt } from "./ResearchEvidence";
import { FileList, ReportFile } from "./ReportFile";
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

export function ReportWorkspace() {
  const task = useOutletContext<Task>();
  const [params, setParams] = useSearchParams();
  const selection = params.get("run");
  const runId = selection || task.latest_run_id;
  const history = useQuery({
    queryKey: ["runs", task.id, task.latest_run_id, task.status],
    queryFn: ({ signal }) => api.runs(task.id, signal),
    retry: false,
  });
  const runs = history.data ?? [];
  const runLabel = (item: Schema["RunSummary"]) =>
    task.status === "CANCELLING" && item.run_id === task.latest_run_id ? "等待停止" : runLabels[item.status];
  const active = runs.find((item) => item.run_id === runId);
  const archived = useQuery({
    queryKey: ["run", task.id, runId, active?.updated_at],
    queryFn: async ({ signal }) => {
      const item = await api.run(task.id, runId!, signal);
      if (item.task_id !== task.id || item.run_id !== runId) throw new Error("运行与当前任务不匹配。");
      return item;
    },
    enabled: !!selection || !!active?.report,
    retry: false,
  });
  const selected = archived.data;
  const executing = selection
    ? !!selected && ["RUNNING", "QUEUED", "PROVISIONING"].includes(selected.status)
    : task.status === "EXECUTING";
  const unavailable = selected?.artifacts.filter((item) => !item.available) ?? [];
  const summary = useQuery({
    ...reportQuery(task.id, runId ?? ""),
    // TaskLayout refreshes an active run. The execution page can already have
    // fetched this report from report.ready before the terminal event arrives.
    enabled: !!runId && !executing && (!selection || !!selected),
  });
  const unpublished = summary.error instanceof ApiRequestError && summary.error.status === 404;
  return (
    <div className="space-y-4 text-ink [overflow-wrap:anywhere]">
      <Link className="inline-flex items-center gap-1 text-xs text-ink-secondary hover:text-ink"
        to={"/tasks/" + encodeURIComponent(task.id) + "/execution"}>
        <ArrowLeft className="size-3.5" />返回执行记录
      </Link>
      {(runs.length > 0 || selection) && (
        <div className="rounded-xl border border-border bg-surface p-3 text-xs">
          <label className="flex items-center gap-3">
            <span className="shrink-0 text-ink-secondary">运行记录</span>
            <select className="min-w-0 flex-1 rounded-lg border border-border-strong bg-canvas p-2"
              value={selection ?? ""} onChange={(event) => {
                const next = new URLSearchParams(params);
                if (event.target.value) next.set("run", event.target.value);
                else next.delete("run");
                setParams(next);
              }}>
              <option value="">跟随最新运行 · {task.latest_run_id}</option>
              {selection && !active && <option value={selection}>{selection}</option>}
              {runs.map((item) =>
                <option key={item.run_id} value={item.run_id}>
                  {new Date(item.created_at).toLocaleString()} · {item.package_version ? "资料包 v" + item.package_version.version + " · " : ""}
                  {item.verdict ? verdictLabels[item.verdict] : runLabel(item)} · {item.run_id}
                </option>)}
            </select>
          </label>
          {selected && <p className="mt-2 text-ink-secondary">
            {runLabel(selected)} · 已选方案 {selected.selected_candidate_ids.join("、") || "未记录"}
          </p>}
          {active && <RunActions key={task.id + ":" + active.run_id} task={task} run={active} />}
          {unavailable.length > 0 && <details className="mt-2 text-amber-200">
            <summary>{unavailable.length} 个工件暂不可用，已保留归档摘要</summary>
            {unavailable.map((file) => <p key={file.artifact_id} className="mt-1 font-mono">
              {file.artifact_id} · {file.unavailable_reason === "missing" ? "文件缺失" :
                file.unavailable_reason === "mismatch" ? "元数据不一致" : "不可读取"} · SHA-256 {file.sha256}
            </p>)}
          </details>}
        </div>
      )}
      {!selection && archived.isError && <ErrorNotice message="归档证据暂不可用，仍可查看本次报告。" retry={() => void archived.refetch()} />}
      {history.isError && <ErrorNotice message="运行列表暂不可用。" retry={() => void history.refetch()} />}
      {selection && archived.isError ? <ErrorNotice message="无法读取所选运行，请核对任务与运行编号。" retry={() => void archived.refetch()} />
        : (selection || active?.report) && archived.isLoading ? <Skeleton />
        : !runId ? <EmptyState title="任务尚无运行记录">完成实验后可在此查看报告。</EmptyState>
        : executing && !summary.data ? (
          <EmptyState title="实验进行中">报告发布后将自动显示，可返回执行记录查看实时日志。</EmptyState>
        )
        : summary.isPending ? <Skeleton />
        : summary.isError ? (
          <ErrorNotice message={unpublished ? "报告尚未发布或暂不可用。" : summary.error.message}
            retry={() => void summary.refetch()} />
        ) : <RunReport key={runId + ":" + summary.data.report.sha256} task={task} archive={selected} report={summary.data} />}
    </div>
  );
}

const runLabels: Record<Schema["RunStatus"], string> = {
  QUEUED: "排队中", PROVISIONING: "准备环境", RUNNING: "运行中", FINISHED: "已完成", FAILED: "失败", CANCELLED: "运行已撤销",
};

function RunReport({ task, report, archive }: { task: Task; report: Report; archive?: Schema["RunDetail"] }) {
  const frozen = archive ? archive.package_version : task.package_version;
  const id = task.id;
  const primary = report.verification;
  const details = useQuery({
    ...reportFileQuery(id, report.run_id, report.report),
    select: (file) => reportDetails(file, primary, frozen),
  });
  const data = details.isSuccess ? details.data : undefined;
  const rows = data?.rows ?? (details.isError && archive?.report?.unavailable_reason === "missing"
    ? archive.attempts.flatMap(({ attempt, verification }) =>
        verification && attempt.run_id === report.run_id && verification.attempt_id === attempt.attempt_id &&
        verification.baseline_id === attempt.baseline_id
          ? [{ attemptId: attempt.attempt_id, candidateId: attempt.candidate_id, result: verification,
            artifact: attempt.patch ?? null, logs: attempt.artifacts, error: undefined }]
          : [])
    : []);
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
          运行 <span className="font-mono">{report.run_id}</span>
          {main && " · 主裁决来自 " + main.candidateId}
          {primary.attempt_id && " · 尝试 " + primary.attempt_id}
        </p>
      </section>
      {details.isPending && <p className="text-xs text-ink-secondary">正在读取报告明细…</p>}
      {details.isError && (
        <ErrorNotice message={"报告明细暂不可用，已保留主裁决摘要。" + details.error.message}
          retry={() => void details.refetch()} />
      )}
      {data && !rows.length && (
        <p className="text-xs text-ink-secondary">本次运行没有方案尝试，以下为基线验证结果。</p>
      )}
      {rows.length > 1 && (
        <div className="flex flex-wrap items-center gap-3">
          <label className="flex min-w-0 flex-1 items-center gap-3 text-xs">
            <span className="shrink-0 text-ink-secondary">方案与尝试</span>
            <select className="min-w-0 max-w-xl flex-1 rounded-lg border border-border-strong bg-surface p-2.5"
              value={current?.attemptId} onChange={(e) => setSelection(e.target.value)}>
              {rows.map((a) => (
                <option value={a.attemptId} key={a.attemptId}>
                  {a === main ? "主裁决 · " : ""}{a.candidateId} · {verdictLabels[a.result.verdict]} · {a.attemptId}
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
              <h3 className="text-sm font-medium">{candidate?.title ?? current.candidateId}</h3>
              {rows.length > 1 && <p className="mt-1 text-xs text-ink-muted">尝试 {current.attemptId}</p>}
              <div className="mt-3 space-y-2 text-xs leading-relaxed text-ink-secondary">
                {!archive && draft.isPending ? "正在核对来源…" : !candidate ? (
                  <p>无法确认本次运行的方案来源。</p>
                ) : (
                  <>
                    {candidate.derivation && <p>推导依据 · {candidate.derivation}</p>}
                    {candidate.evidence_ids.map((key) => {
                      const source = plan?.source_evidence.find((s) => s.evidence_id === key);
                      return source ? <EvidenceExcerpt key={key} source={source} />
                        : <p key={key}>无法确认引用 {key}</p>;
                    })}
                    {!candidate.derivation && !candidate.evidence_ids.length && "未提供来源说明。"}
                  </>
                )}
                {!archive && draft.isError && <ErrorNotice message={draft.error.message} retry={() => void draft.refetch()} />}
              </div>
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
                  : <p className="pt-1 text-xs text-ink-secondary">本次尝试未产出补丁。</p>}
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
