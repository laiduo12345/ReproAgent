import { useState, type ReactNode } from "react";
import { Lock, ScanSearch } from "lucide-react";
import type { Schema } from "./api/contracts";
import { CandidateSolution } from "./CandidateSolution";
import { EmptyState } from "./components";
import { ResearchEvidence } from "./ResearchEvidence";
import type { PlanReview } from "./useResearchReview";

function reveal(id: string) {
  requestAnimationFrame(() => {
    const target = document.getElementById(id);
    target?.focus({ preventScroll: true });
    target?.scrollIntoView({ block: "nearest" });
  });
}

export function ResearchDocument({
  draft,
  goal,
  review,
  wide,
  children,
}: {
  draft: Schema["PlanDraft"];
  goal?: Schema["GoalCardVersion"] | null;
  review: PlanReview;
  wide: boolean;
  children: ReactNode;
}) {
  const [showSources, setShowSources] = useState(false);
  const [citation, setCitation] = useState<{ candidate: string; source: string } | null>(null);
  const sources = new Map(draft.source_evidence.map((item) => [item.evidence_id, item]));
  const browsing = !wide && showSources;
  const evidence = (
    <ResearchEvidence
      draft={draft}
      active={citation?.source}
      locate={(candidate, source) => {
        setCitation({ candidate, source });
        setShowSources(false);
        reveal(`candidate-${candidate}`);
      }}
    />
  );
  return (
    <div className="flex min-h-0 min-w-0 flex-1">
      {wide && (
        <div className="w-[clamp(220px,20cqw,300px)] shrink-0 overflow-y-auto border-r border-border bg-sidebar">
          {evidence}
        </div>
      )}
      <div className="@container/doc min-w-0 flex-1 overflow-y-auto">
        <div className="mx-auto max-w-3xl px-4 pb-6 pt-6 [overflow-wrap:anywhere] @min-[460px]/doc:px-7">
          <div className="mb-4 space-y-3 empty:hidden">{children}</div>
          <div className="flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-ink-secondary">
            <span className="inline-flex items-center gap-1.5 text-indigo-300">
              <ScanSearch className="size-4" aria-hidden="true" />
              {!goal
                ? "研究草稿"
                : goal.research_mode === "specified"
                  ? "验证指定方案"
                  : "自动研究"}
            </span>
            {goal && (
              <span className="inline-flex items-center gap-1">
                <Lock className="size-3" aria-hidden="true" />
                目标 v{goal.version} 已冻结
              </span>
            )}
            <span>草稿 v{draft.reference.version}</span>
          </div>
          <h2 id="research-title" tabIndex={-1} className="mt-2 text-lg font-semibold tracking-tight text-ink">
            {goal?.goal.value || "研究与方案审阅"}
          </h2>
          <div className="mt-2 space-y-1 whitespace-pre-wrap text-[13px] leading-relaxed text-[#C0C8DB]">
            <p>
              <span className="mr-2 text-ink-secondary">实际</span>
              {draft.observed_behavior}
            </p>
            <p>
              <span className="mr-2 text-ink-secondary">预期</span>
              {draft.expected_behavior}
            </p>
            {goal?.specified_solution && (
              <p>
                <span className="mr-2 text-ink-secondary">指定方案</span>
                {goal.specified_solution}
              </p>
            )}
          </div>
          <div className="mt-5 flex flex-wrap items-center gap-x-4 border-b border-border text-[13px]">
            {wide || !sources.size ? (
              <h3 className="py-2.5 font-medium">候选方案 · {draft.candidates.length}</h3>
            ) : (
              <div role="group" aria-label="研究内容" className="flex gap-4">
                {([false, true] as const).map((isSource) => (
                  <button
                    type="button"
                    key={String(isSource)}
                    aria-pressed={browsing === isSource}
                    className="inline-flex items-center gap-1.5 border-b-2 border-transparent py-2.5 text-ink-secondary hover:text-ink aria-pressed:border-indigo-400 aria-pressed:text-ink"
                    onClick={() => setShowSources(isSource)}
                  >
                    {isSource ? "全部来源" : "候选方案"}
                    <span className="rounded bg-elevated px-1.5 text-[11px]">
                      {isSource ? sources.size : draft.candidates.length}
                    </span>
                  </button>
                ))}
              </div>
            )}
            {!browsing && review.editable && draft.candidates.length > 0 && (
              <span className="ml-auto py-1.5 text-xs text-ink-secondary">
                {draft.candidates.length > 1 && "可多选 · "}尚未验证
              </span>
            )}
          </div>
          {browsing && evidence}
          <div hidden={browsing} className="divide-y divide-border">
            {draft.candidates.length === 0 && (
              <div className="mt-4">
                <EmptyState title="未找到可用方案（Not found）">
                  当前无法启动实验，可查看已有材料并补充问题信息。
                </EmptyState>
              </div>
            )}
            {draft.candidates.map((item) => (
              <CandidateSolution
                key={item.candidate_id}
                item={item}
                sources={sources}
                wide={wide}
                review={review}
                active={citation?.candidate === item.candidate_id ? citation.source : undefined}
                onCite={(source) => {
                  const candidate = item.candidate_id;
                  if (!wide && citation?.candidate === candidate && citation.source === source) {
                    setCitation(null);
                  } else {
                    setCitation({ candidate, source });
                    if (wide) reveal(`source-${source}`);
                  }
                }}
              />
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}
