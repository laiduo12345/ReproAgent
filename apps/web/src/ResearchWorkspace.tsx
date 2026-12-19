import { taskTitle } from "./display";
import { comparisonPlan, PlanChanges } from "./PlanChanges";
import { ResearchChat } from "./ResearchChat";
import { ResearchReviewActions, ReviewHistory } from "./ResearchReviewActions";
import { InputActivity } from "./PublicInputs";
import { ResearchActivity } from "./ResearchActivity";
import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { ArrowRight, BookOpen, Lock, Package, ScanSearch } from "lucide-react";
import { Link } from "react-router-dom";
import { sameVersion } from "./api/report";
import type { Schema } from "./api/contracts";
import { Button, EmptyState, ErrorNotice, Skeleton, VersionTag } from "./components";
import { FrozenDetails, PlanArtifactPanel } from "./PlanArtifactPanel";
import { ResearchDocument } from "./ResearchDocument";
import { useResearchReview, type PlanReview } from "./useResearchReview";
import { useWorkspace } from "./store";

function ResearchStatus({ children }: { children: ReactNode }) {
  return (
    <div className="min-h-0 flex-1 overflow-y-auto">
      <div className="mx-auto w-full max-w-3xl space-y-4 px-4 py-8 sm:px-6">{children}</div>
    </div>
  );
}

export function ResearchWorkspace({ task }: { task: Schema["TaskDetail"] }) {
  const [details, open] = useState(false);
  if (!task.research_chat || !task.goal_version)
    return <ResearchDetails task={task}/>;
  if (!details) return <ResearchChat task={task} details={() => open(true)}/>;
  return <>
    <div className="px-4 pt-2"><Button size="sm" onClick={() => open(false)}>返回研究对话</Button></div>
    <ResearchDetails task={task}/>
  </>;
}

function ResearchDetails({task}: {task: Schema["TaskDetail"]}) {
  const {
    versions,
    beforeGoal,
    researching,
    pendingReview,
    goal,
    plan,
    outcome,
    matchingGoal,
    matchingPlan,
    checkingPlan,
    record,
    readingRecord,
    historyError,
    reviewKey,
    review,
    feedback,
    feedbackDisabled,
    taskReadFailed,
    refreshTask,
    refresh,
  } = useResearchReview(task);
  const lastRevision = useRef(task.revision);
  const reviewReady = beforeGoal || researching || (!plan.isPending && !checkingPlan &&
    (!plan.data || !goal.isPending) && (!task.research_status || !outcome.isPending));
  useLayoutEffect(() => {
    if (!reviewReady || lastRevision.current === task.revision) return;
    lastRevision.current = task.revision;
    // A disappearing dialog or candidate can leave focus on the body.
    if (document.activeElement === document.body) document.getElementById("research-title")?.focus({ preventScroll: true });
  }, [reviewReady, task.revision]);
  const frozen = task.goal_version && <div className="flex flex-wrap items-center gap-2 text-xs">
    {task.package_version && <VersionTag prefix="资料包 v" version={task.package_version.version} frozen />}
    <ReviewHistory task={task} />
    {record && task.latest_run_id && record.run_ids.includes(task.latest_run_id) &&
      <Link className="inline-flex items-center gap-1 text-indigo-300 underline underline-offset-4"
        to={`/tasks/${encodeURIComponent(task.id)}/execution`}>
        查看执行阶段 <ArrowRight className="size-3.5" aria-hidden="true" />
      </Link>}
    {readingRecord && <span role="status">正在核对正式资料包…</span>}
    {task.package_version && !record && !readingRecord &&
      <ErrorNotice message="无法核对正式资料包和运行记录。" retry={() => void refresh()} />}
  </div>;
  const notice = taskReadFailed
    ? <ErrorNotice message="未能核对最新任务状态，请重新读取后再操作。" retry={() => void refresh()} />
    : feedback.waitingForTask
    ? <p role="status">补充要求已受理，正在核对任务状态。<Button size="sm" onClick={() => void refresh()}>重新读取</Button></p>
    : feedback.conflict ? <p role="alert">反馈未生效，任务状态或版本已变化。请重新核对当前记录。</p>
    : !feedback.form && feedback.message ? <p role="alert">{feedback.message}</p> : null;

  if (beforeGoal)
    return (
      <ResearchStatus>
        {frozen}
        {notice}
        <EmptyState title="请先确认研究目标" icon={<Lock className="size-5" />}>
          <Link
            className="text-indigo-300 underline underline-offset-4"
            to={`/tasks/${encodeURIComponent(task.id)}/chat`}
          >
            返回对话审阅目标
          </Link>
        </EmptyState>
      </ResearchStatus>
    );
  if (researching)
    return (
      <ResearchStatus>
        {frozen}
        {notice}
        <div className="flex items-center gap-2 text-sm text-indigo-300">
          <ScanSearch className="size-4" aria-hidden="true" />
          {goal.data?.research_mode === "specified" ? "验证指定方案" : "方案研究"}
          {task.goal_version && (
            <VersionTag version={task.goal_version.version} prefix="目标 v" frozen />
          )}
        </div>
        <h2 id="research-title" tabIndex={-1} className="text-lg font-semibold [overflow-wrap:anywhere]">
          {goal.data?.goal.value ?? taskTitle(task)}
        </h2>
        {goal.data?.specified_solution && (
          <p className="break-words text-sm text-ink-secondary">
            指定方案：{goal.data.specified_solution}
          </p>
        )}
        {goal.isError && (
          <ErrorNotice message={goal.error.message} retry={() => void goal.refetch()} />
        )}
        <InputActivity id={task.id} requests={versions?.input_requests}/>
        <ResearchActivity revision={task.revision} />
        <div
          role="status"
          className="flex flex-wrap items-center gap-3 border-t border-border pt-4 text-sm text-ink-secondary"
        >
          <span className="size-2 animate-pulse rounded-full bg-indigo-400" />
          正在研究，发布草稿后会自动显示候选方案。
          <Button size="sm" onClick={() => void refreshTask()}>
            刷新研究结果
          </Button>
        </div>
      </ResearchStatus>
    );

  const readError = outcome.error ?? plan.error ?? (plan.data && goal.error);
  if (readError) {
    return (
      <ResearchStatus>
        {frozen}
        <ResearchActivity />
        <ErrorNotice message={readError.message} retry={() => void refresh()} />
      </ResearchStatus>
    );
  }
  if (plan.isPending || (plan.data && goal.isPending) || (task.research_status && outcome.isPending)) {
    return (
      <ResearchStatus>
        {frozen}
        <ResearchActivity />
        <Skeleton />
      </ResearchStatus>
    );
  }
  if (!plan.data) {
    const result = outcome.data;
    const budget = task.waiting_reason === "budget_exhausted";
    const title = budget ? "研究等待预算授权"
      : task.waiting_reason === "plan_change" ? "方案变更等待人工审批"
      : result?.status === "not_found" ? "未找到可用方案"
      : result?.status === "needs_input" ? "研究等待补充条件"
      : result?.status === "budget_exhausted" ? "研究等待预算授权"
      : result?.status === "failed" ? "研究因技术故障中止"
      :
      task.status === "FAILED"
        ? "任务失败，未取得研究草稿"
        : pendingReview
          ? "任务已进入确认阶段，但未能读取方案"
          : "暂无可审阅方案";
    return (
      <ResearchStatus>
        {frozen}
        {notice}
        <ResearchActivity />
        {record && <FrozenDetails record={record} />}
        <EmptyState title={title} icon={<BookOpen className="size-5" />}>
          {!budget && result?.status === "needs_input" && <p>请根据下列问题补充条件后再发起下一轮研究。</p>}
          {budget && feedback.receipt && <p>已记录要求，等待预算审批。无需再次提交。</p>}
          {(budget || result?.status === "budget_exhausted") && <p>请打开顶栏的人工审批，核对已用额度并决定是否追加预算。</p>}
          {result?.status === "failed" && <p>请检查研究服务的模型或检索配置。已确认的目标和输入仍保留。</p>}
          <Button className="mt-3" onClick={() => void refresh()}>
            刷新研究结果
          </Button>
        </EmptyState>
        {result && (!budget || result.status === "budget_exhausted") && <ResearchOutcomeDetails result={result} />}
        {task.status === "WAITING_USER" && task.waiting_reason === "research_followup" && task.goal_version &&
          (result?.status === "needs_input" || result?.status === "not_found") &&
          <ResearchReviewActions key={reviewKey} feedback={feedback} job={result.job_id}
            disabled={feedbackDisabled || outcome.isFetching} />}
      </ResearchStatus>
    );
  }

  const { reference } = plan.data;
  const isFrozen = record && record.package.package_id === reference.object_id &&
    record.package.version === reference.version && sameVersion(record.package.goal_version, plan.data.goal_version);
  return (
    <ReviewLayout
      key={reviewKey}
      draft={plan.data}
      goal={matchingGoal ? goal.data : null}
      review={review}
      frozen={isFrozen ? record : undefined}
    >
      {frozen}
      {notice}
      <ResearchActivity />
      {pendingReview && reference.version > 1 && review.editable && !review.selected.length &&
        <p role="status" className="text-sm text-indigo-200">草稿已更新至 v{reference.version}。请重新审阅，保留的方案也需重新勾选。</p>}
      {pendingReview && versions?.drafts[0]?.draft.reference.content_hash === reference.content_hash &&
        <PlanChanges id={task.id} before={comparisonPlan(versions)} plan={plan.data}/>}
      {review.editable && <ResearchReviewActions key={reviewKey} feedback={feedback}
        disabled={feedbackDisabled} draft={plan.data} />}
      {checkingPlan && <p role="status">正在核对新版草稿…</p>}
      {!checkingPlan && !matchingPlan && (
        <ErrorNotice
          message={historyError?.message ?? "当前草稿与发布记录不一致，请重新读取后再审阅。"}
          retry={() => void refresh()}
        />
      )}
      {outcome.data && <ResearchNotices result={outcome.data} />}
      {!matchingGoal && (
        <ErrorNotice
          message="无法核对目标版本，请重新读取目标和方案。"
          retry={() => void refresh()}
        />
      )}
      {!pendingReview && !task.package_version && (
        <p className="text-sm text-ink-secondary">当前任务不处于方案确认阶段，研究草稿仅供查看。</p>
      )}
    </ReviewLayout>
  );
}

function ResearchNotices({ result }: { result: Schema["ResearchOutcome"] }) {
  return (
    <>
      {result.questions.length > 0 && (
        <section aria-label="研究追问" className="rounded-lg border border-border p-3 text-sm">
          <h3 className="font-medium text-ink">研究追问</h3>
          <ul className="mt-1 list-disc space-y-1 pl-5 text-ink-secondary">
            {result.questions.map((question, index) => (
              <li key={index} className="break-words">{question}</li>
            ))}
          </ul>
        </section>
      )}
      {result.warnings.map((warning, index) => (
        <p key={index} role="status" className="rounded-lg border border-amber-500/30 p-3 text-sm text-amber-200">
          {warning}
        </p>
      ))}
    </>
  );
}

function ResearchOutcomeDetails({ result }: { result: Schema["ResearchOutcome"] }) {
  return (
    <section aria-label="本轮研究结果" className="space-y-3 text-sm text-ink-secondary">
      <ResearchNotices result={result} />
      {result.sources.length > 0 && <details>
        <summary className="cursor-pointer">本轮来源（{result.sources.length}）</summary>
        <ul className="mt-2 space-y-2">{result.sources.map((source) => (
          <li key={source.evidence_id} className="break-words">
            {/^https?:\/\//i.test(source.source_url)
              ? <a href={source.source_url} target="_blank" rel="noreferrer" className="break-all text-indigo-300 underline">{source.source_url}</a>
              : <span>{source.source_url}</span>}
            <p>{source.excerpt}</p>
          </li>
        ))}</ul>
      </details>}
    </section>
  );
}

function ReviewLayout({
  draft,
  goal,
  review,
  frozen,
  children,
}: {
  draft: Schema["PlanDraft"];
  goal?: Schema["GoalCardVersion"] | null;
  review: PlanReview;
  frozen?: Schema["FrozenPackage"];
  children: ReactNode;
}) {
  const container = useRef<HTMLDivElement>(null);
  const { planPanelOpen, setPlanPanelOpen } = useWorkspace();
  const [mobileOpen, setMobileOpen] = useState(false);
  const [layout, setLayout] = useState<"wide" | "normal" | "compact">("normal");

  // The history sidebar can change the available width without a window resize.
  useLayoutEffect(() => {
    const observer = new ResizeObserver(([entry]) => {
      const width = entry.contentRect.width;
      setLayout(width >= 1120 ? "wide" : width >= 810 ? "normal" : "compact");
      if (width >= 810) setMobileOpen(false);
    });
    observer.observe(container.current!);
    return () => observer.disconnect();
  }, []);

  const compact = layout === "compact";
  const panelOpen = compact ? mobileOpen : planPanelOpen;
  function close() {
    if (compact) setMobileOpen(false);
    else setPlanPanelOpen(false);
    requestAnimationFrame(() => {
      const toggle = !compact && document.getElementById("plan-panel-toggle");
      (toggle || document.getElementById("open-plan-panel"))?.focus();
    });
  }

  return (
    <div
      ref={container}
      className="research-layout flex min-h-0 min-w-0 flex-1 overflow-hidden"
      onKeyDown={(event) => {
        if (event.key === "Escape" && panelOpen) close();
      }}
    >
      <div className={compact && panelOpen ? "hidden" : "flex min-w-0 flex-1 flex-col"}>
        <ResearchDocument
          draft={draft}
          goal={goal}
          review={review}
          wide={layout === "wide" && draft.source_evidence.length > 0}
        >
          {children}
          {!panelOpen && review.message && <ErrorNotice message={review.message} />}
        </ResearchDocument>
        {!panelOpen && (
          <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-t border-border bg-surface px-4 py-3 text-xs text-ink-secondary">
            <span aria-live="polite">
              {review.editable ? `已选 ${review.selected.length} 项方案` : "研究草稿 · 只读"}
            </span>
            <Button
              id="open-plan-panel"
              variant="primary"
              onClick={() => (compact ? setMobileOpen(true) : setPlanPanelOpen(true))}
            >
              <Package className="size-4" aria-hidden="true" />
              {review.editable ? "审阅资料包" : "查看审阅详情"}
            </Button>
          </div>
        )}
      </div>
      {panelOpen && (
        <PlanArtifactPanel
          draft={draft}
          review={review}
          frozen={frozen}
          compact={compact}
          onClose={close}
        />
      )}
    </div>
  );
}
