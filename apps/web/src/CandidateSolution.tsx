import { BookOpen, ChevronDown, GitBranch, Link2, Sparkles } from "lucide-react";
import type { Schema } from "./api/contracts";
import { MarkdownMessage } from "./MarkdownMessage";
import { EvidenceExcerpt } from "./ResearchEvidence";
import type { PlanReview } from "./useResearchReview";

export function SolutionStep({ text }: { text: string }) {
  if (text.includes("```")) return <MarkdownMessage text={text} />;
  // The API returns plain steps, including unfenced Python assignments.
  if (/^\s*(?:[\w.]+(?:\[.+?\])?\s*=\s*\w+(?:\.|\(|\[)|(?:from \S+ )?import \w+)/.test(text)) {
    return (
      <pre className="overflow-x-auto whitespace-pre-wrap rounded-lg border border-border bg-[#10141D] px-3 py-2.5 font-mono text-[12.5px] leading-relaxed text-indigo-100">
        <code>{text}</code>
      </pre>
    );
  }
  return <p className="whitespace-pre-wrap leading-relaxed text-[#D4DCEB]">{text}</p>;
}

export function CandidateSolution({
  item,
  sources,
  review,
  wide,
  active,
  onCite,
}: {
  item: Schema["CandidateSolution"];
  sources: Map<string, Schema["SourceEvidence"]>;
  review: PlanReview;
  wide: boolean;
  active?: string;
  onCite: (id: string) => void;
}) {
  const checked = review.selected.some((candidate) => candidate.candidate_id === item.candidate_id);
  const excerpt = active ? sources.get(active) : undefined;
  return (
    <article
      id={`candidate-${item.candidate_id}`}
      tabIndex={-1}
      className={`relative min-w-0 scroll-m-5 space-y-2.5 py-5 [overflow-wrap:anywhere] ${
        checked
          ? "before:absolute before:inset-y-5 before:-left-3 before:w-0.5 before:rounded-full before:bg-indigo-400"
          : ""
      }`}
    >
      <div className="flex flex-wrap items-center gap-x-3 gap-y-2">
        <h3 className="min-w-0 text-[15px] font-semibold text-ink">
          {review.editable ? (
            <label className="flex cursor-pointer items-start gap-3">
              <input
                type="checkbox"
                className="mt-1 size-4 shrink-0 accent-indigo-500"
                disabled={review.disabled}
                checked={checked}
                onChange={() => review.toggle(item.candidate_id)}
              />
              <span className={checked ? "text-indigo-200" : ""}>{item.title}</span>
            </label>
          ) : (
            item.title
          )}
        </h3>
        <div className="flex flex-wrap gap-1.5 text-[11px]">
          {review.editable && (
            <button type="button" disabled={review.feedbackDisabled} onClick={() => review.supplement(item)}
              aria-label={`针对这项补充 · ${item.title}`}
              className="rounded px-1.5 py-1 text-indigo-300 hover:bg-hover hover:underline disabled:opacity-50">
              针对这项补充
            </button>
          )}
          {item.evidence_ids.length > 0 && (
            <span className="inline-flex items-center gap-1 rounded-md border border-indigo-400/25 bg-indigo-500/10 px-2 py-0.5 text-indigo-300">
              <BookOpen className="size-3" aria-hidden="true" />
              外部出处
            </span>
          )}
          {item.derivation && (
            <span className="inline-flex items-center gap-1 rounded-md border border-purple-400/25 bg-purple-500/10 px-2 py-0.5 text-purple-200">
              <Sparkles className="size-3" aria-hidden="true" />
              Agent 推导
            </span>
          )}
        </div>
      </div>
      <div
        className={`min-w-0 space-y-3 text-[13px] ${review.editable ? "@min-[460px]/doc:pl-7" : ""}`}
      >
        {item.prerequisites.length > 0 && (
          <p className="whitespace-pre-wrap leading-relaxed text-[#C0C8DB]">
            <span className="mr-2 text-xs text-ink-secondary">适用前提</span>
            {item.prerequisites.join("；")}
          </p>
        )}
        {item.steps.length === 1 ? (
          <SolutionStep text={item.steps[0]} />
        ) : (
          <ol className="ml-4 list-decimal space-y-2 marker:text-ink-secondary">
            {item.steps.map((step, i) => (
              <li key={i}>
                <SolutionStep text={step} />
              </li>
            ))}
          </ol>
        )}
        <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-indigo-300">
          {item.evidence_ids.map((id, index) => (
            <button
              type="button"
              key={id}
              onClick={() => onCite(id)}
              aria-controls={wide ? `source-${id}` : undefined}
              aria-expanded={wide ? undefined : active === id}
              aria-pressed={wide ? active === id : undefined}
              className="flex min-w-0 items-center gap-1.5 py-1 text-left hover:text-indigo-100 aria-pressed:underline"
            >
              <Link2 className="size-3.5 shrink-0" aria-hidden="true" />
              <span>{sources.get(id)?.locator || "研究来源 " + (index + 1)}</span>
              {!wide && (
                <ChevronDown
                  className={`size-3.5 shrink-0 ${active === id ? "rotate-180" : ""}`}
                  aria-hidden="true"
                />
              )}
            </button>
          ))}
          {item.derivation && (
            <details className="group w-full">
              <summary className="inline-flex cursor-pointer list-none items-center gap-1.5 py-1 hover:text-indigo-100 [&::-webkit-details-marker]:hidden">
                <GitBranch className="size-3.5" aria-hidden="true" />
                推导依据
                <ChevronDown className="size-3.5 group-open:rotate-180" aria-hidden="true" />
              </summary>
              <p className="mt-2 whitespace-pre-wrap rounded-r-lg border-l-2 border-purple-400/60 bg-purple-400/5 p-3 leading-relaxed text-[#D4DCEB]">
                {item.derivation}
              </p>
            </details>
          )}
        </div>
        {!wide && excerpt && (
          <div className="rounded-r-lg border-l-2 border-indigo-400 bg-indigo-500/10 p-3">
            <EvidenceExcerpt source={excerpt} />
          </div>
        )}
      </div>
    </article>
  );
}
