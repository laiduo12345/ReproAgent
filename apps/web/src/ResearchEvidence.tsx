import { CornerUpLeft, ExternalLink, Library } from "lucide-react";
import type { Schema } from "./api/contracts";

type Source = Schema["SourceEvidence"];

export function EvidenceExcerpt({ source }: { source: Source }) {
  const url = source.source_url;
  return (
    <div className="space-y-2 text-xs leading-relaxed [overflow-wrap:anywhere]">
      <h4 className="text-[13px] font-semibold text-ink">{source.locator || source.evidence_id}</h4>
      <p className="whitespace-pre-wrap text-[#CCD4E7]">{source.excerpt}</p>
      {/^https?:\/\//i.test(url) ? (
        <a
          href={url}
          target="_blank"
          rel="noreferrer"
          className="block break-all text-indigo-300 underline decoration-indigo-400/30 underline-offset-2 hover:text-indigo-100"
        >
          {url} <ExternalLink className="inline size-3" aria-hidden="true" />
        </a>
      ) : (
        <span className="block break-all text-ink-secondary">{url}</span>
      )}
      <time dateTime={source.retrieved_at} className="block text-[11px] text-ink-secondary">
        检索于 {new Date(source.retrieved_at).toLocaleString()}
      </time>
    </div>
  );
}

export function ResearchEvidence({
  draft,
  active,
  locate,
}: {
  draft: Schema["PlanDraft"];
  active?: string;
  locate: (candidateId: string, evidenceId: string) => void;
}) {
  return (
    <aside aria-label="证据来源" className="min-w-0 space-y-3 px-4 py-5">
      <h3 className="flex items-center gap-2 text-[13px] font-semibold">
        <Library className="size-4 text-indigo-300" aria-hidden="true" />
        证据来源
        <span className="ml-auto text-xs font-normal text-ink-secondary">
          {draft.source_evidence.length} 条
        </span>
      </h3>
      {draft.source_evidence.map((source) => (
        <article
          key={source.evidence_id}
          id={`source-${source.evidence_id}`}
          tabIndex={-1}
          aria-current={active === source.evidence_id ? "true" : undefined}
          className="scroll-m-3 space-y-2 rounded-xl border border-border bg-surface p-3 aria-[current=true]:border-indigo-400/70 aria-[current=true]:bg-indigo-500/10"
        >
          <EvidenceExcerpt source={source} />
          {draft.candidates
            .filter((item) => item.evidence_ids.includes(source.evidence_id))
            .map((item) => (
              <button
                key={item.candidate_id}
                type="button"
                className="flex items-start gap-1.5 py-1 text-left text-xs leading-relaxed text-indigo-300 hover:text-indigo-100"
                onClick={() => locate(item.candidate_id, source.evidence_id)}
              >
                <CornerUpLeft className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />
                <span className="[overflow-wrap:anywhere]">定位到「{item.title}」</span>
              </button>
            ))}
        </article>
      ))}
    </aside>
  );
}
