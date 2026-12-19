import { useId, useState, type ReactNode } from "react";
import type { Schema } from "./api/contracts";
import type { RunAttempt } from "./api/execution-artifacts";
import { SolutionStep } from "./CandidateSolution";
import { ErrorNotice, StatusBadge, verdictLabels } from "./components";
import { FileList, ReportFile } from "./ReportFile";
import { EvidenceExcerpt } from "./ResearchEvidence";
import { CheckMark, VerificationChecks } from "./VerificationChecks";

type Result = Schema["VerificationResult"];
type Attempt = RunAttempt & { result: Result };

export function ReportText({ text }: { text: string }) {
  return <>{text.split(/(`[^`\n]+`)/).map((part, i) => i % 2
    ? <code key={i} className="rounded bg-hover px-1 py-0.5 text-[0.85em] text-indigo-100">{part.slice(1, -1)}</code>
    : part)}</>;
}

function changeTitle(attempt: Attempt, changes?: string[]) {
  if (attempt.error) return "变更记录";
  if (attempt.artifact && changes?.length) return "代码与环境";
  if (changes?.length) return "环境变更";
  if (attempt.artifact) return "代码改动";
  return "变更记录";
}

function AttemptStatus({ result }: { result: Result }) {
  const checks = result.fix_verification.assertions;
  const passed = checks.filter(item => item.passed).length;
  if (result.verdict === "VERIFIED_CONDITIONAL" && checks.length && checks.length === passed) {
    return <span>{passed}/{checks.length} 检查通过</span>;
  }
  if (result.verdict === "REPRODUCED_UNRESOLVED" && passed < checks.length) {
    return <span>{checks.length - passed}/{checks.length} 检查未通过</span>;
  }
  return <span>{verdictLabels[result.verdict]}</span>;
}

export function AttemptList({ rows, primary, selected, labels, changes, onSelect }: {
  rows: Attempt[];
  primary: Result;
  selected?: string;
  labels: Map<string, string>;
  changes?: Map<string, string[]>;
  onSelect: (id: string) => void;
}) {
  const candidates = new Set(rows.map(row => row.candidateId));
  const passedCount = rows.filter(row => row.result.verdict === "VERIFIED_CONDITIONAL").length;
  return <section aria-label="方案与尝试" className="space-y-2.5 pt-1.5">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h3 className="text-sm font-semibold">方案与结果</h3>
      <span className="text-ink-secondary">
        {candidates.size} 个方案 · {rows.length} 次尝试 · {passedCount} 次有条件通过
      </span>
    </div>
    <div className="divide-y divide-border overflow-hidden rounded-xl border border-border bg-surface">
      {rows.map(row => {
        const { attemptId, result } = row;
        const environment = changes?.get(attemptId) ?? [];
        const passed = result.verdict === "VERIFIED_CONDITIONAL";
        const failed = result.verdict === "REPRODUCED_UNRESOLVED";
        return <button type="button" key={attemptId} aria-pressed={attemptId === selected}
          aria-controls="attempt-detail" onClick={() => onSelect(attemptId)}
          className="grid w-full grid-cols-[auto_minmax(0,1fr)] items-center gap-x-2.5 gap-y-1.5 border-l-[3px] border-l-transparent px-3 py-3 text-left transition-colors hover:bg-elevated focus-visible:-outline-offset-2 aria-pressed:border-l-indigo-400 aria-pressed:bg-indigo-400/10 @min-[610px]/report:grid-cols-[auto_minmax(0,1fr)_auto] @min-[610px]/report:pr-4">
          <CheckMark status={passed ? "PASSED" : failed ? "FAILED" : "INCONCLUSIVE"} />
          <span className="flex min-w-0 flex-wrap items-center gap-2">
            <span className="text-[13px] leading-5 font-medium"><ReportText text={labels.get(attemptId)!} /></span>
            {attemptId === primary.attempt_id && <span className="rounded-md bg-indigo-400/15 px-1.5 py-0.5 text-[11px] text-indigo-200">主裁决</span>}
          </span>
          <span className="col-start-2 flex flex-wrap items-center justify-between gap-2 @min-[610px]/report:col-start-3">
            <span className={passed ? "text-emerald-300" : failed ? "text-rose-300" : "text-amber-300"}>
              <AttemptStatus result={result} />
            </span>
            <span className="text-right text-ink-secondary @min-[610px]/report:w-24">
              {row.error ? "补丁引用异常" : !row.artifact && !environment.length ? "无补丁" :
                row.artifact ? changeTitle(row, environment) : `环境变更 ${environment.length} 项`}
            </span>
          </span>
        </button>;
      })}
    </div>
  </section>;
}

function Solution({ candidate, sources }: {
  candidate: Schema["CandidateSolution"];
  sources?: Schema["SourceEvidence"][];
}) {
  return <div className="space-y-4 text-[13px] leading-relaxed">
    {candidate.derivation && <div className="space-y-1.5">
      <h4 className="font-medium">推导依据</h4>
      <p className="whitespace-pre-wrap text-ink-secondary"><ReportText text={candidate.derivation} /></p>
    </div>}
    {!!candidate.prerequisites.length && <div className="space-y-1.5">
      <h4 className="font-medium">前提条件</h4>
      {candidate.prerequisites.map((line, i) => <p key={i} className="text-ink-secondary"><ReportText text={line} /></p>)}
    </div>}
    {!!candidate.steps.length && <div className="space-y-2">
      <h4 className="font-medium">方案步骤</h4>
      <ol className="space-y-2">
        {candidate.steps.map((text, i) => <li key={i} className="flex items-baseline gap-2">
          <span className="shrink-0 font-mono text-xs text-ink-muted">{i + 1}.</span>
          <div className="min-w-0 flex-1"><SolutionStep text={text} /></div>
        </li>)}
      </ol>
    </div>}
    {!!candidate.evidence_ids.length ? <div className="space-y-2">
      <h4 className="font-medium">方案来源</h4>
      {candidate.evidence_ids.map(key => {
        const source = sources?.find(s => s.evidence_id === key);
        return source ? <EvidenceExcerpt key={key} source={source} />
          : <p key={key}>无法确认该引用</p>;
      })}
    </div> : !candidate.derivation && <p className="text-ink-secondary">未提供来源说明。</p>}
  </div>;
}

export function AttemptDetails({ taskId, attempt, title, candidate, sources, changes, pending, error }: {
  taskId: string;
  attempt: Attempt;
  title: string;
  candidate?: Schema["CandidateSolution"];
  sources?: Schema["SourceEvidence"][];
  changes?: string[];
  pending: boolean;
  error: ReactNode;
}) {
  const [tab, setTab] = useState(0);
  const id = useId();
  const tabs = ["结论与验证", "原理与步骤", changeTitle(attempt, changes)];
  return <section id="attempt-detail" aria-label="尝试详情"
    className="rounded-xl border border-border bg-surface px-3 py-4 @min-[540px]/report:px-5">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h3 className="text-sm leading-relaxed font-semibold"><ReportText text={title} /></h3>
      <output aria-label="当前尝试裁决"><StatusBadge status={attempt.result.verdict} /></output>
    </div>
    <div role="tablist" aria-label="方案详情" className="mt-2 flex gap-4 border-b border-border text-[13px]">
      {tabs.map((name, index) => (
        <button type="button" role="tab" key={index} id={id + index} aria-selected={index === tab}
          tabIndex={index === tab ? 0 : -1} aria-controls={id + "-panel"}
          onClick={() => setTab(index)}
          onKeyDown={event => {
            const next = { ArrowRight: (index + 1) % tabs.length, ArrowLeft: (index + tabs.length - 1) % tabs.length,
              Home: 0, End: tabs.length - 1 }[event.key];
            if (next == null) return;
            event.preventDefault();
            setTab(next);
            document.getElementById(id + next)?.focus();
          }}
          className="-mb-px border-b-2 border-transparent py-2.5 text-ink-secondary hover:text-ink aria-selected:border-indigo-400 aria-selected:font-medium aria-selected:text-ink">
          {name}
        </button>
      ))}
    </div>
    <div role="tabpanel" id={id + "-panel"} aria-labelledby={id + tab} tabIndex={0} className="space-y-3.5 pt-3.5">
      {tab === 0 && <VerificationChecks taskId={taskId} result={attempt.result} />}
      {tab === 1 && (pending ? <p>正在核对来源…</p> : candidate ? (
        <Solution candidate={candidate} sources={sources} />
      ) : <><p className="text-ink-secondary">无法确认本次运行的方案来源。</p>{error}</>)}
      {tab === 2 && <>
        {changes && (changes.length ? <div className="space-y-2">
          <h4 className="text-[13px] font-medium">依赖与环境变量变更</h4>
          <ul className="divide-y divide-border rounded-lg bg-canvas px-3 font-mono leading-relaxed">
            {changes.map((line, i) => <li key={i} className="whitespace-pre-wrap py-2.5">{line}</li>)}
          </ul>
        </div> : <p className="text-ink-secondary">依赖和环境变量与原始环境一致。</p>)}
        {attempt.artifact ? <ReportFile taskId={taskId} name="方案补丁" file={attempt.artifact} patch defaultOpen />
          : attempt.error ? <ErrorNotice message={attempt.error} />
          : <p className="text-ink-secondary">{changes?.length ? "本次记录了环境变更，未提供文件补丁。" : "本次尝试未产出补丁。"}</p>}
      </>}
    </div>
    {!!attempt.logs.length && <details className="mt-4 border-t border-border pt-3 text-ink-secondary">
      <summary className="hover:text-ink">执行日志 · {attempt.logs.length} 份</summary>
      <div className="mt-3 divide-y divide-border"><FileList taskId={taskId} name="执行日志" files={attempt.logs} /></div>
    </details>}
  </section>;
}
