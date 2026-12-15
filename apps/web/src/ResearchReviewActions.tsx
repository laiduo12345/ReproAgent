import { useLayoutEffect, useRef, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { api } from "./api/client";
import type { ResearchFeedback } from "./useResearchFeedback";
import type { Schema } from "./api/contracts";
import { Button } from "./components";
import { Dialog } from "./Dialog";

type Task = Schema["TaskDetail"];

export function ReviewHistory({ task }: { task: Task }) {
  const [open, setOpen] = useState(false);
  const history = useQuery({
    queryKey: ["research-versions", task.id, task.revision],
    enabled: open, retry: false, queryFn: () => api.researchVersions(task.id),
  });
  return <>
    <Button size="sm" variant="ghost" onClick={() => setOpen(true)}>版本与勾选记录</Button>
    {open && <Dialog title="版本与勾选记录" onDismiss={() => setOpen(false)}>
      {history.isPending && <p>正在读取确认记录…</p>}
      {history.error && <p role="alert">{history.error.message}</p>}
      {history.data?.packages.map(({ package: pkg, run_ids }) => (
        <section key={pkg.content_hash} className="space-y-2 text-sm [overflow-wrap:anywhere]">
          <h3 className="font-semibold">资料包 v{pkg.version} · 已冻结</h3>
          {pkg.candidates.filter(c => pkg.selected_candidate_ids.includes(c.candidate_id))
            .map(c => <p key={c.candidate_id}>已选 · {c.title}</p>)}
          <p>验收条件 · {pkg.verification_oracle.acceptance_assertions.join("、")}</p>
          <details><summary>执行权限</summary><pre className="whitespace-pre-wrap">{JSON.stringify(pkg.execution_scope, null, 2)}</pre></details>
          {run_ids.map(run => <Link className="block text-indigo-300 underline" key={run}
            to={`/tasks/${encodeURIComponent(task.id)}/report?run=${encodeURIComponent(run)}`}>运行 {run}</Link>)}
        </section>
      ))}
      {history.data?.drafts.map(({ draft, confirmable }) => <details key={draft.reference.content_hash}
        className="border-t border-border pt-2 text-sm [overflow-wrap:anywhere]">
        <summary>草稿 v{draft.reference.version} · {confirmable ? "当前审阅" : "只读"}</summary>
        {draft.candidates.map(c => <p className="mt-1" key={c.candidate_id}>{c.title} · {c.steps.join("、")}</p>)}
      </details>)}
      {history.data?.goals.map(goal => <details key={goal.content_hash} className="text-sm [overflow-wrap:anywhere]">
        <summary>目标 v{goal.version} · {goal.goal.value}</summary>
        <p>预期 · {goal.expected_behavior.value}</p>
        <p>验收 · {goal.acceptance_criteria.map(c => c.value).join("、")}</p>
      </details>)}
    </Dialog>}
  </>;
}

type FeedbackProps = {
  feedback: ResearchFeedback;
  draft?: Schema["PlanDraft"];
  job?: string;
  disabled: boolean;
};

export function ResearchReviewActions(props: FeedbackProps) {
  const { feedback, disabled, job } = props;
  return <div className="flex flex-wrap items-center gap-3 text-xs">
    <Button size="sm" disabled={disabled} onClick={() => feedback.open()}>
      {job ? "补充条件并继续研究" : "补充研究"}
    </Button>
    {!disabled && <Link className="text-indigo-300 underline underline-offset-4" to="/tasks">稍后审阅</Link>}
    <span className="text-ink-secondary">{job ? "可稍后返回回答" : "保留草稿，离开后需重新勾选"}</span>
    {feedback.form && <FeedbackDialog {...props} />}
  </div>;
}

function FeedbackDialog({ feedback, draft, job, disabled }: FeedbackProps) {
  const candidate = feedback.form?.candidate;
  const prefix = candidate ? `针对「${candidate.title}」（${candidate.candidate_id}）` : "";
  const [text, setText] = useState(prefix);
  const [keep, setKeep] = useState<string[]>([]);
  const [revise, setRevise] = useState(false);
  const input = useRef<HTMLTextAreaElement>(null);
  useLayoutEffect(() => {
    input.current?.focus();
    input.current?.setSelectionRange(prefix.length, prefix.length);
  }, [prefix]);
  const { busy } = feedback;
  const trimmed = text.trim();
  function submit() {
    feedback.submit({
      draft_version: draft?.reference, research_job_id: job, feedback: trimmed,
      keep_candidate_ids: revise ? [] : keep, action: revise ? "revise_goal" : "research",
    });
  }
  return <Dialog title={job ? "补充研究条件" : "补充研究"} onDismiss={feedback.close}>
    <p className="text-xs leading-5 text-ink-secondary">沿用本任务的剩余额度。提交后旧稿只读，新方案需重新勾选。</p>
    {candidate && <p className="break-all text-indigo-200">针对方案 · {candidate.title}（{candidate.candidate_id}）</p>}
    <label className="block text-sm">补充要求
      <textarea ref={input} className="mt-2 block min-h-24 w-full rounded-lg border border-border bg-transparent p-2"
        disabled={busy} value={text} maxLength={4000} placeholder="例如，保留第一项，再找兼容 pandas 1.5 的方案"
        onChange={e => setText(e.target.value)} />
    </label>
    {draft && !revise && <fieldset className="space-y-2 text-sm">
      <legend className="mb-2 text-xs text-ink-secondary">希望保留的方案（可选，不授权执行）</legend>
      {draft.candidates.map(c => <label key={c.candidate_id} className="flex items-center gap-2 [overflow-wrap:anywhere]">
        <input type="checkbox" checked={keep.includes(c.candidate_id)} disabled={busy}
          onChange={e => setKeep(e.target.checked ? [...keep, c.candidate_id] : keep.filter(k => k !== c.candidate_id))} />
        {c.title}
      </label>)}
    </fieldset>}
    <label className="flex items-center gap-2 text-sm"><input type="checkbox" disabled={busy} checked={revise}
      onChange={e => setRevise(e.target.checked)} />需要更改目标、验收条件或指定方法</label>
    {revise && <p className="text-xs">创建新版目标草稿，请到对话页编辑并重新确认后再研究。</p>}
    {feedback.message && <p role="alert" className="text-xs text-amber-200">{feedback.message}</p>}
    <Button disabled={disabled || !trimmed || trimmed === prefix || trimmed.length > 4000} onClick={submit}>
      {busy ? "正在核对…" : revise ? "创建目标新版本" : "提交补研"}
    </Button>
  </Dialog>;
}
