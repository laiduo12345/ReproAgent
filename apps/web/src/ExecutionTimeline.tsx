import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Check, ChevronDown, ChevronRight, CircleAlert, Clock3, Info, LoaderCircle, Minus, X } from "lucide-react";
import { readArtifactText } from "./api/artifacts";
import type { Schema } from "./api/contracts";
import { isRecord } from "./api/execution-artifacts";
import { ErrorNotice, verdictLabels } from "./components";
import { formatCommandDuration, systemCheckLabels } from "./display";
import type { Group, Step, Tone } from "./execution-timeline";
import type { ExecutionRun } from "./useExecutionRun";
import { PatchPreview } from "./RunChanges";

const colors: Record<Tone, string> = {
  done: "text-emerald-300", running: "text-indigo-300", warn: "text-amber-200",
  failed: "text-rose-300", skipped: "text-ink-muted", idle: "text-ink-muted", info: "text-ink-secondary",
};
const labels = {
  done: "已完成", running: "进行中", warn: "需注意", failed: "未通过",
  skipped: "未执行", idle: "尚未开始", info: "操作记录",
};

export function StatusMark({ tone, small, index }: { tone: Tone; small?: boolean; index?: number }) {
  const Icon = { done: Check, running: LoaderCircle, warn: CircleAlert, failed: X, skipped: Minus, info: Info, idle: Clock3 }[tone];
  return <span role="img" aria-label={labels[tone]} className={"inline-grid shrink-0 place-items-center rounded-full " +
    (small ? "mt-0.5 size-4 " : "size-5 bg-current/10 ") + colors[tone]}>
    {index != null && tone === "idle" ? index + 1 : <Icon aria-hidden="true"
      className={"size-3.5 " + (tone === "running" ? "motion-safe:animate-spin" : "")} />}
  </span>;
}

export function Elapsed({ start, end, compact }: { start?: number; end?: number; compact?: boolean }) {
  const [now, setNow] = useState(Date.now);
  useEffect(() => {
    if (end != null || start == null) return;
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, [start, end]);
  if (start == null) return null;
  const seconds = Math.max(0, Math.floor(((end ?? now) - start) / 1000));
  const pad = (n: number) => String(n).padStart(2, "0");
  const short = end != null && seconds === 0 ? "<1s" : seconds + "s";
  return <time className="shrink-0 font-mono text-xs text-ink-secondary tabular-nums">
    {compact && seconds < 60 ? short : pad(Math.floor(seconds / 60)) + ":" + pad(seconds % 60)}
  </time>;
}

// Read only a matching, integrity-checked artifact from the published report. Never display
// the argv / working-directory header, even if a log was truncated or cannot be decoded.
export function commandStreams(text: string) {
  const separator = "\n--- stdout ---\n";
  const split = text.indexOf(separator);
  if (split >= 0) {
    const header: unknown = JSON.parse(text.slice(0, split));
    if (!isRecord(header) || !Array.isArray(header.argv)) throw new Error("命令记录头无效。");
    return text.slice(split + separator.length).replace("\n--- stderr ---\n", "\n").trim();
  }
  const data: unknown = JSON.parse(text);
  if (!isRecord(data) || typeof data.stdout !== "string" || typeof data.stderr !== "string")
    throw new Error("此记录没有可预览的命令输出。");
  return [data.stdout, data.stderr].filter(Boolean).join("\n").trim();
}

function Output({ taskId, file }: { taskId: string; file: Schema["ArtifactRef"] }) {
  const query = useQuery({
    queryKey: ["execution-output", taskId, file.artifact_id, file.sha256],
    queryFn: async ({ signal }) => commandStreams(await readArtifactText(taskId, file, signal)),
    retry: false,
  });
  if (query.isError) return <ErrorNotice message="无法预览输出，请在报告中检查原始记录。" retry={() => void query.refetch()} />;
  if (query.isPending) return <p>正在校验输出…</p>;
  return <pre className="max-h-60 overflow-auto whitespace-pre-wrap [overflow-wrap:anywhere]">
    {query.data || "命令未产生输出。"}
  </pre>;
}

type Props = { taskId: string; run: ExecutionRun };
function StepRow({ step, taskId, file }: { step: Step; taskId: string; file?: Schema["ArtifactRef"] }) {
  const [open, setOpen] = useState(false);
  const a = step.activity;
  const extra = a.status === "denied" ? "已拒绝" : a.status === "failed" && !a.verdict ? "操作失败" :
    a.exit_code != null && a.kind !== "trigger" && !a.verdict ? "退出码 " + a.exit_code : null;
  const title = a.kind !== "baseline_result" ? step.title : a.verdict
    ? verdictLabels[a.verdict] : a.status === "completed" ? "已确认原始输入可触发目标故障" : step.title;
  return <li className="min-w-0">
    <div className="flex items-start gap-2.5">
      <StatusMark small tone={step.tone} />
      <div className={"min-w-0 flex-1 leading-5 [overflow-wrap:anywhere] " +
        (step.tone === "running" ? "font-medium text-ink" : step.tone === "warn" || step.tone === "failed"
          ? colors[step.tone] : "text-ink-secondary")}>
        {title}
        {extra && <span className="ml-2 text-xs">{extra}</span>}
        {a.total != null && a.passed != null && a.kind !== "system_checks" &&
          <span className="ml-2 text-xs">检查通过 {a.passed}/{a.total}</span>}
      </div>
      {file && <button type="button" aria-expanded={open} onClick={() => setOpen(!open)}
        className="shrink-0 text-xs leading-5 text-indigo-300 hover:underline">
        {open ? "收起" : "查看输出"}
      </button>}
    </div>
    {open && file && <div className="mt-2 ml-6 space-y-2 rounded-lg border border-border bg-terminal p-3 text-xs leading-5">
      {a.elapsed_ms != null && <p>命令耗时 {formatCommandDuration(a.elapsed_ms)}{a.exit_code != null && " · 退出码 " + a.exit_code}</p>}
      <Output taskId={taskId} file={file} />
    </div>}
  </li>;
}

function GroupSteps({ taskId, run, group }: Props & { group: Group }) {
  const evidence = run.evidence.data;
  const a = group.candidate;
  const row = a && evidence?.rows.find(item => item.attemptId === a.attempt_id && item.candidateId === a.candidate_id);
  const logs = row ? [...row.logs, ...row.result.fix_verification.artifacts] :
    group.phase === "baseline_reproduction" ? evidence?.baselineLogs : [];
  const files = new Map(logs?.map(file => [file.artifact_id, file]));
  const changes = row && evidence?.changes.get(row.attemptId);
  const checks = row?.result.fix_verification.assertions ?? [];
  return <div className="mb-4 ml-5 space-y-3 border-l border-border-strong pl-3 text-[13px] @min-[600px]/task:ml-10 @min-[600px]/task:pl-5">
    <ul className="space-y-3">
      {group.steps.map((step, i) => <StepWithPhase key={step.id} step={step} taskId={taskId}
        newPhase={!!a && step.activity.stage === "independent_verification" &&
          group.steps[i - 1]?.activity.stage !== "independent_verification"}
        file={files.get(step.activity.log_artifact_id ?? "")} />)}
    </ul>
    {!group.steps.length && <p className="text-xs text-ink-secondary">开始于 {new Date(group.start).toLocaleString()}</p>}
    {!!changes?.length && <div className="space-y-1 text-xs text-ink-secondary">
      <p className="font-medium text-ink">环境变更</p>
      {changes.map((line, i) => <p key={i} className="break-all font-mono">{line}</p>)}
    </div>}
    {!!checks.length && <details className="text-xs text-ink-secondary">
      <summary className="cursor-pointer text-indigo-300">查看验证结果 · {checks.filter(c => c.passed).length}/{checks.length} 通过</summary>
      {checks.map((c, i) => <div key={i} className="mt-2 flex items-start gap-2 break-all">
        <StatusMark small tone={c.passed ? "done" : "failed"} />
        <div className="leading-5">{c.rule?.basis || systemCheckLabels.get(c.assertion_id) || "检查 " + (i + 1)}
          {(c.expected != null || c.observed != null) &&
            <p className="text-ink-muted">预期 {c.expected ?? "无记录"} · 实际 {c.observed ?? "无记录"}</p>}
        </div>
      </div>)}
    </details>}
    {row?.artifact && <InlinePatch key={row.attemptId} taskId={taskId} file={row.artifact} title={group.title} />}
  </div>;
}

function StepWithPhase({ newPhase, ...props }: Parameters<typeof StepRow>[0] & { newPhase: boolean }) {
  return <>
    {newPhase && <li className="flex items-center gap-3 text-xs text-ink-muted">独立验证<span className="h-px flex-1 bg-border" /></li>}
    <StepRow {...props} />
  </>;
}

function InlinePatch({ file, title, taskId }: { file: Schema["ArtifactRef"]; title: string; taskId: string }) {
  const [open, setOpen] = useState(false);
  return <div>
    <button type="button" className="text-xs text-indigo-300 hover:underline" aria-expanded={open}
      onClick={() => setOpen(!open)}>{open ? "收起改动" : "查看改动"}</button>
    {open && <div className="mt-2 flex h-80 flex-col overflow-auto rounded-lg border border-border bg-sidebar py-3">
      <PatchPreview taskId={taskId} artifact={file} label={title} />
    </div>}
  </div>;
}

export function ExecutionTimeline({ taskId, run, opened, toggle }: Props & {
  opened: Set<string>; toggle: (id: string) => void;
}) {
  const { timeline: view } = run;
  const [showHelp, setShowHelp] = useState(false);
  const help = view.active?.candidate?.recheck ? "复用已冻结的修复快照，仅重新验证，不再修改代码。"
    : view.current === "baseline_reproduction" ? "按已确认的步骤重跑原始输入。命令出现报错时，仍需核对它是否与目标故障一致。"
    : view.current === "independent_verification" ? "在独立沙箱中验证修复。自测结果与正式验证结论分开记录。"
    : view.current === "solution_execution" ? "按已确认的方案调整文件或依赖。每个方案的自测、重试和独立验证记录在同一组。"
    : "准备原始运行环境并核对依赖。所需时间取决于本地缓存、网络和项目配置。";
  const tint = { failed: "border-rose-400/25 bg-rose-400/5", warn: "border-amber-400/25 bg-amber-400/5",
    done: "border-emerald-400/25 bg-emerald-400/5" };
  return <section aria-label="执行进度" className="h-full overflow-auto overscroll-contain">
    <div className="mx-auto max-w-4xl px-3 py-4 @min-[650px]/task:px-6 @min-[650px]/task:py-5">
      <div className={"mb-4 rounded-xl border px-4 py-3 " + (view.tone === "done" || view.tone === "failed" || view.tone === "warn"
        ? tint[view.tone] : "border-indigo-300/15 bg-indigo-300/[0.06]")}>
        <div className="flex flex-wrap items-center gap-3">
          {view.tone === "running" ? <span className="size-2.5 rounded-full bg-indigo-400 motion-safe:animate-pulse" /> :
            <StatusMark tone={view.tone} />}
          <div role="status" className="min-w-0 flex-1 basis-44 [overflow-wrap:anywhere]">
            <h2 className="text-sm font-medium">{view.focus}</h2>
            {view.subtitle && view.subtitle !== view.focus && <p className="mt-1 text-xs text-ink-secondary">{view.subtitle}</p>}
          </div>
          {view.running && view.active && view.active.phase !== "report" && <button type="button"
            className="flex items-center gap-1.5 text-xs text-indigo-200 hover:underline" aria-expanded={showHelp}
            onClick={() => setShowHelp(!showHelp)}><Info className="size-3.5" />{showHelp ? "收起说明" : "操作说明"}</button>}
        </div>
        {showHelp && view.running && view.active?.phase !== "report" &&
          <p className="mt-3 border-t border-border pt-2 text-xs leading-5 text-ink-secondary">{help}</p>}
      </div>
      {run.evidence.isError && <ErrorNotice message={run.evidence.error.message} retry={() => void run.evidence.refetch()} />}
      <div className="divide-y divide-border">
        {view.groups.map(group => {
          const isOpen = opened.has(group.id);
          const Chevron = isOpen ? ChevronDown : ChevronRight;
          return <section key={group.id} id={"activity-" + group.id} className="py-1">
            <button type="button" aria-expanded={isOpen} onClick={() => toggle(group.id)}
              className="flex w-full items-center gap-2 rounded-lg px-1 py-3 text-left hover:bg-hover/60">
              <Chevron className="size-3.5 shrink-0 text-ink-muted" /><StatusMark tone={group.tone} />
              <span className="flex min-w-0 flex-1 flex-wrap items-baseline gap-x-3 gap-y-1 [overflow-wrap:anywhere]">
                <span className="text-sm font-medium">{group.title}</span>
                <span className={"text-xs " + (group.candidate || group.tone === "failed" || group.tone === "warn"
                  ? colors[group.tone] : "text-ink-muted")}>{group.summary}</span>
              </span>
              <Elapsed compact start={group.start} end={group.end} />
            </button>
            {isOpen && <GroupSteps taskId={taskId} run={run} group={group} />}
          </section>;
        })}
      </div>
    </div>
  </section>;
}
