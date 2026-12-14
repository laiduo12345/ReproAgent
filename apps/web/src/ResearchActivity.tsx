import { useMemo } from "react";
import { ShieldCheck, Terminal } from "lucide-react";
import type { Schema, TaskEvent } from "./api/contracts";
import { useTaskEvents } from "./TaskEventProvider";

type Outcome = NonNullable<Schema["ResearchProgressPayload"]["outcome"]>;
const outcomes = { completed: "完成", denied: "拒绝", failed: "失败" };
const clock = new Intl.DateTimeFormat("zh-CN", { hour12: false, timeStyle: "medium" });

// Execution audits are system logs. Only the exact public gateway vocabulary
// is eligible for the trace. Never include arbitrary log text or arguments.
const executionAudit = /^execution (exec_cmd|read_file|write_file|apply_patch|list_files|export_diff|unknown) (completed|denied|failed)$/;

function ToolResult({ tool, outcome }: { tool?: string | null; outcome?: Outcome | null }) {
  return (
    <span className="inline-flex flex-wrap items-center gap-1.5">
      <code className="text-ink">{tool ?? "未标明工具"}</code>
      <span className={outcome === "denied" ? "text-amber-200" : outcome === "failed" ? "text-rose-300" : "text-indigo-200"}>
        {outcome ? outcomes[outcome] : "结果未提供"}
      </span>
    </span>
  );
}

function Trace({ title, events, expanded }: {
  title: string;
  events: TaskEvent[];
  expanded: boolean;
}) {
  return (
    <details open={expanded} className="rounded-lg border border-border bg-surface/60 text-xs text-ink-secondary">
      <summary className="cursor-pointer break-all px-3 py-2.5 hover:text-ink">
        {title} · {events.length} 条
      </summary>
      <ol aria-label={title} className="max-h-64 space-y-2 overflow-auto border-t border-border p-3">
        {events.map((event) => {
          const progress = event.type === "research.progress" ? event.payload : null;
          const audit = event.type === "log" && executionAudit.exec(event.payload.message);
          const warning = progress && ["degraded", "empty", "lookup_failed"].includes(progress.kind);
          return (
            <li key={event.event_id} className="flex items-start gap-2 leading-5">
              <time className="shrink-0 font-mono text-ink-muted" dateTime={event.timestamp}>
                {clock.format(new Date(event.timestamp))}
              </time>
              {progress && (progress.kind === "tool"
                ? <ToolResult tool={progress.tool} outcome={progress.outcome} />
                : <span className={warning ? "text-amber-200" : ""}>{progress.summary}</span>)}
              {audit && <ToolResult tool={audit[1]} outcome={audit[2] as Outcome} />}
            </li>
          );
        })}
      </ol>
    </details>
  );
}

function groupedActivity(events: TaskEvent[], includeExecution: boolean) {
  const groups = new Map<string, TaskEvent[]>();
  for (const event of events) {
    let label: string;
    if (event.type === "research.progress") {
      label = event.payload.job_id ? "研究轮次 " + event.payload.job_id : "早期研究 · 轮次未知";
    } else if (includeExecution && event.type === "log" && event.payload.channel === "system" &&
               executionAudit.test(event.payload.message)) {
      label = "执行 Run " + event.run_id;
    } else continue;
    if (!groups.has(label)) groups.set(label, []);
    groups.get(label)!.push(event);
  }
  return [...groups];
}

export function ResearchActivity({ chat = false, expanded = false }: { chat?: boolean; expanded?: boolean }) {
  const { events } = useTaskEvents();
  const groups = useMemo(() => groupedActivity(events, chat), [events, chat]);
  if (!groups.length) return null;
  const Icon = chat ? ShieldCheck : Terminal;
  return (
    <section aria-label={chat ? "工具调用与研究记录" : "研究过程"} className="space-y-2">
      <h3 className="flex items-center gap-1.5 text-xs font-medium text-indigo-200">
        <Icon className="size-3.5" aria-hidden="true" />
        {chat ? "工具调用与研究记录 · PolicyGuard" : "研究过程"}
      </h3>
      {groups.map(([title, rows], index) => (
        <Trace key={title} title={title} events={rows} expanded={expanded && index === groups.length - 1} />
      ))}
    </section>
  );
}
