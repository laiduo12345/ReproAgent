import { useLayoutEffect, useRef, useState, type ReactNode } from "react";
import { ArrowRight, BookOpen, Lock, Package, ScanSearch } from "lucide-react";
import { Link } from "react-router-dom";
import type { Schema } from "./api/contracts";
import { Button, EmptyState, ErrorNotice, Skeleton, VersionTag } from "./components";
import { PlanArtifactPanel } from "./PlanArtifactPanel";
import { ResearchDocument } from "./ResearchDocument";
import { useResearchProgress, useResearchReview, type PlanReview } from "./useResearchReview";
import { useWorkspace } from "./store";

function ResearchStatus({ children }: { children: ReactNode }) {
  return (
    <div className="min-h-0 flex-1 overflow-y-auto">
      <div className="mx-auto w-full max-w-3xl space-y-4 px-4 py-8 sm:px-6">{children}</div>
    </div>
  );
}

function FrozenPackage({ task }: { task: Schema["TaskDetail"] }) {
  if (!task.package_version) return null;
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-lg border border-indigo-400/25 bg-indigo-500/10 px-3 py-2.5 text-xs text-indigo-100">
      <VersionTag prefix="资料包 v" version={task.package_version.version} frozen />
      <span>研究草稿仅供回顾，当前无法查看冻结时的勾选记录。</span>
      <Link
        className="inline-flex items-center gap-1 text-indigo-200 underline underline-offset-4"
        to={`/tasks/${encodeURIComponent(task.id)}/execution`}
      >
        查看执行阶段 <ArrowRight className="size-3.5" aria-hidden="true" />
      </Link>
    </div>
  );
}

export function ResearchWorkspace({ task }: { task: Schema["TaskDetail"] }) {
  const {
    beforeGoal,
    researching,
    pendingReview,
    goal,
    plan,
    matchingGoal,
    reviewKey,
    review,
    refreshTask,
    refresh,
  } = useResearchReview(task);
  const activity = useResearchProgress(task.id, researching);
  const frozen = <FrozenPackage task={task} />;

  if (beforeGoal)
    return (
      <ResearchStatus>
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
        <div className="flex items-center gap-2 text-sm text-indigo-300">
          <ScanSearch className="size-4" aria-hidden="true" />
          {goal.data?.research_mode === "specified" ? "验证指定方案" : "方案研究"}
          {task.goal_version && (
            <VersionTag version={task.goal_version.version} prefix="目标 v" frozen />
          )}
        </div>
        <h2 className="text-lg font-semibold [overflow-wrap:anywhere]">
          {goal.data?.goal.value ?? task.title}
        </h2>
        {goal.data?.specified_solution && (
          <p className="break-words text-sm text-ink-secondary">
            指定方案：{goal.data.specified_solution}
          </p>
        )}
        {goal.isError && (
          <ErrorNotice message={goal.error.message} retry={() => void goal.refetch()} />
        )}
        {activity.length > 0 && (
          <ol aria-label="最近研究活动" className="space-y-2 rounded-lg border border-border p-3 text-sm text-ink-secondary">
            {activity.map((event) => (
              <li key={event.event_id}>
                <time dateTime={event.timestamp} className="mr-2 text-xs">{new Date(event.timestamp).toLocaleTimeString()}</time>
                {event.payload.summary}
                {event.payload.tool && ` ${event.payload.tool}`}
                {event.payload.outcome && ` · ${{ completed: "完成", denied: "拒绝", failed: "失败" }[event.payload.outcome]}`}
              </li>
            ))}
          </ol>
        )}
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

  const readError = plan.error ?? (plan.data && goal.error);
  if (readError) {
    return (
      <ResearchStatus>
        {frozen}
        <ErrorNotice message={readError.message} retry={() => void refresh()} />
      </ResearchStatus>
    );
  }
  if (plan.isPending || (plan.data && goal.isPending)) {
    return (
      <ResearchStatus>
        {frozen}
        <Skeleton />
      </ResearchStatus>
    );
  }
  if (!plan.data) {
    const title =
      task.status === "FAILED"
        ? "任务失败，未取得研究草稿"
        : pendingReview
          ? "任务已进入确认阶段，但未能读取方案"
          : "暂无可审阅方案";
    return (
      <ResearchStatus>
        {frozen}
        <EmptyState title={title} icon={<BookOpen className="size-5" />}>
          <Button className="mt-3" onClick={() => void refresh()}>
            刷新研究结果
          </Button>
        </EmptyState>
      </ResearchStatus>
    );
  }

  return (
    <ReviewLayout
      key={reviewKey}
      draft={plan.data}
      goal={matchingGoal ? goal.data : null}
      review={review}
      frozenVersion={task.package_version?.version}
    >
      {frozen}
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

function ReviewLayout({
  draft,
  goal,
  review,
  frozenVersion,
  children,
}: {
  draft: Schema["PlanDraft"];
  goal?: Schema["GoalCardVersion"] | null;
  review: PlanReview;
  frozenVersion?: number;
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
          frozenVersion={frozenVersion}
          compact={compact}
          onClose={close}
        />
      )}
    </div>
  );
}
