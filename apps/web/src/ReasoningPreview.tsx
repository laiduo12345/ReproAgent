import { ArrowDown, Check, ChevronDown, Sparkles } from "lucide-react";
import { useId, useLayoutEffect, useRef, useState } from "react";
import type { LiveTurn } from "./clarification";

export function ReasoningPreview({ text, turn }: { text?: string; turn?: LiveTurn }) {
  const id = useId();
  const viewport = useRef<HTMLDivElement>(null);
  const [expanded, setExpanded] = useState(true);
  const [following, setFollowing] = useState(true);
  const hasText = Boolean(text?.trim());

  useLayoutEffect(() => {
    const el = viewport.current;
    // Reflowing the text when the goal panel opens can change the last visible line.
    if (!el || !expanded || !following || typeof ResizeObserver === "undefined") return;
    const observer = new ResizeObserver(() => { el.scrollTop = el.scrollHeight; });
    observer.observe(el);
    return () => observer.disconnect();
  }, [expanded, following, hasText]);

  useLayoutEffect(() => {
    const el = viewport.current;
    if (el && expanded && following) el.scrollTop = el.scrollHeight;
  }, [text, expanded, following]);

  if (!hasText && !turn) return null;
  const label = hasText ? "思考摘要" : "处理进度";
  return (
    <div className="pb-1">
      <div className="flex min-h-6 items-center gap-2 text-xs">
        <button type="button" aria-expanded={expanded} aria-controls={id}
          onClick={() => setExpanded(open => !open)}
          className="inline-flex shrink-0 items-center gap-1.5 rounded text-ink-secondary transition-colors hover:text-ink">
          <Sparkles className="size-3.5 text-indigo-300/80" aria-hidden="true" />
          {label}
          <ChevronDown aria-hidden="true" className={`size-3.5 motion-safe:transition-transform ${expanded ? "" : "-rotate-90"}`} />
        </button>
        {turn && (hasText || !expanded) && (
          <span role="status" title={turn.steps.join(" → ")}
            className="flex min-w-0 items-center gap-1.5 text-ink-muted">
            <span className="size-1.5 shrink-0 rounded-full bg-indigo-300 motion-safe:animate-pulse" />
            <span className="truncate">{turn.stage}</span>
          </span>
        )}
        {hasText && expanded && !following && (
          <button type="button" onClick={() => setFollowing(true)}
            className="ml-auto inline-flex shrink-0 items-center gap-1 rounded px-1 py-0.5 text-[11px] text-indigo-300 hover:bg-indigo-400/10">
            <ArrowDown className="size-3" aria-hidden="true" />
            {turn ? "回到最新" : "回到底部"}
          </button>
        )}
      </div>
      <div id={id} hidden={!expanded} className="ml-1.5 mt-1 border-l-2 border-indigo-300/20 pl-3">
        {hasText ? (
          <div ref={viewport} role="region" aria-label="思考摘要内容" tabIndex={0}
            onScroll={({ currentTarget: el }) => {
              if (el.clientHeight) setFollowing(el.scrollHeight - el.scrollTop - el.clientHeight <= 3);
            }}
            className="max-h-[3lh] overflow-y-auto whitespace-pre-wrap pr-2 text-[13px] leading-5 text-[#939EB3] [overflow-wrap:anywhere] [scrollbar-color:#39435A_transparent] [scrollbar-width:thin]">
            {text}
          </div>
        ) : (
          <ol aria-live="polite" className="flex flex-wrap items-center gap-x-3 text-xs leading-5 text-ink-secondary">
            {turn?.steps.map((step, i) => (
              <li key={i} className="inline-flex items-center gap-1">
                {i === turn.steps.length - 1
                  ? <span className="size-1.5 rounded-full bg-indigo-300 motion-safe:animate-pulse" />
                  : <Check className="size-3 text-emerald-300/80" aria-hidden="true" />}
                {step}
              </li>
            ))}
          </ol>
        )}
      </div>
    </div>
  );
}
