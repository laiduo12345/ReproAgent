import { useMemo, useState } from "react";
import { ShieldCheck, Terminal } from "lucide-react";
import type { Schema, TaskEvent } from "./api/contracts";
import { useTaskEvents } from "./TaskEventProvider";

type Outcome = NonNullable<Schema["ResearchProgressPayload"]["outcome"]>;
const outcomes = { completed: "完成", denied: "拒绝", failed: "失败" };
const clock = new Intl.DateTimeFormat("zh-CN", { hour12: false, timeStyle: "medium" });

// Execution audits are system logs. Only the exact public gateway vocabulary
// is eligible for the trace. Never include arbitrary log text or arguments.
const executionAudit = /^execution (exec_cmd|read_file|write_file|apply_patch|list_files|export_diff|unknown) (completed|denied|failed)$/;

const tools = new Map([
  ["search_public", "检索公开资料"], ["fetch_public", "读取公开网页"],
  ["list_task_inputs", "查看附件清单"], ["validate_plan_environment", "预检执行环境"],
  ["inspect_environment", "检查运行环境"], ["read_artifact_slice", "读取文件片段"], ["exec_cmd", "执行命令"],
  ["read_file", "读取文件"], ["write_file", "写入文件"], ["apply_patch", "应用补丁"],
  ["list_files", "查看文件列表"], ["export_diff", "导出文件变更"],
]);

function ToolResult({ tool, outcome }: { tool?: string | null; outcome?: Outcome | null }) {
  return (
    <span className="inline-flex flex-wrap items-center gap-1.5">
      <span className="text-ink">{tool ? tools.get(tool) ?? "未知操作" : "未标明工具"}</span>
      <span className={outcome === "denied" ? "text-amber-200" : outcome === "failed" ? "text-rose-300" : "text-indigo-200"}>
        {outcome ? outcomes[outcome] : "结果未提供"}
      </span>
    </span>
  );
}

function Trace({ title, events, expanded, chat }: {
  title: string;
  events: TaskEvent[];
  expanded: boolean;
  chat: boolean;
}) {
  const [open, setOpen] = useState(expanded);
  const progress = events.filter(event => event.type === "research.progress");
  const latest = progress.at(-1)?.payload;
  const sources = progress.filter(event => event.payload.kind === "source").length;
  const warning = progress.some(event => ["degraded", "empty", "lookup_failed"].includes(event.payload.kind));
  // The API publishes counts and per-candidate reasons under the same event kind.
  const feedback = progress.filter(event => event.payload.kind === "feedback_summary");
  const counts = feedback.find(event => event.payload.summary.startsWith("补研方案："));
  const hasReasons = feedback.some(event => event.payload.summary.startsWith("补研依据："));
  return (
    <details open={open} onToggle={e => setOpen(e.currentTarget.open)}
      className="rounded-lg border border-border bg-surface/60 text-xs text-ink-secondary">
      <summary className="cursor-pointer break-all px-3 py-2.5 hover:text-ink">
        <span>{title} · {events.length} 条</span>
        {!chat && latest && <>
          {sources > 0 && <span className="ml-2">来源记录 {sources} 条</span>}
          {warning && <span className="ml-2 text-amber-200">检索有提示</span>}
          {!open && <span className="mt-1.5 block text-indigo-200">
            {counts ? counts.payload.summary : latest.kind === "tool"
              ? <ToolResult tool={latest.tool} outcome={latest.outcome} /> : latest.summary}
          </span>}
        </>}
      </summary>
      {(open || chat) && <ol aria-label={title} className="max-h-64 space-y-2 overflow-auto border-t border-border p-3">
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
      </ol>}
      {open && counts && !hasReasons && !chat && <p className="border-t border-border px-3 py-2 text-ink-muted">
        当前记录仅提供变化数量，未提供逐项采纳或排除理由。
      </p>}
    </details>
  );
}

function groupedActivity(events: TaskEvent[], includeExecution: boolean) {
  const groups = new Map<string, TaskEvent[]>();
  let research = 0, execution = 0;
  for (const event of events) {
    let label: string;
    if (event.type === "research.progress") {
      label = event.payload.job_id ? "research:" + event.payload.job_id : "早期研究记录";
    } else if (includeExecution && event.type === "log" && event.payload.channel === "system" &&
               executionAudit.test(event.payload.message)) {
      label = event.run_id ? "execution:" + event.run_id : "早期执行记录";
    } else continue;
    if (!groups.has(label)) groups.set(label, []);
    groups.get(label)!.push(event);
  }
  return [...groups].map(([key, rows]) => ({
    key, rows,
    title: key.startsWith("research:") ? `第 ${++research} 轮研究`
      : key.startsWith("execution:") ? `第 ${++execution} 次执行` : key,
  }));
}

export function ResearchActivity({ chat = false, expanded = false, revision }: {
  chat?: boolean; expanded?: boolean; revision?: number;
}) {
  const { events } = useTaskEvents();
  const groups = useMemo(() => groupedActivity(events, chat), [events, chat]);
  // A previously completed job may still be the last group during queueing.
  const start = revision === undefined ? undefined : events.filter(event =>
    event.type === "task.status_changed" && event.payload.status === "RESEARCHING" &&
    event.payload.revision === revision).at(-1);
  const current = start && events.filter(event => event.type === "research.progress" &&
    event.payload.job_id && event.seq > start.seq).at(-1);
  if (!groups.length && revision === undefined) return null;
  const Icon = chat ? ShieldCheck : Terminal;
  return (
    <section aria-label={chat ? "工具调用与研究记录" : "研究过程"} className="space-y-2">
      <h3 className="flex items-center gap-1.5 text-xs font-medium text-indigo-200">
        <Icon className="size-3.5" aria-hidden="true" />
        {chat ? "工具调用与研究记录" : "研究过程"}
      </h3>
      {revision !== undefined && !current &&
        <p className="text-xs text-ink-secondary">等待本次研究的进度记录…</p>}
      {groups.map(({ key, title, rows }, index) => (
        <Trace key={key} title={title} events={rows} chat={chat}
          expanded={expanded ? index === groups.length - 1 : !!current && rows.includes(current)} />
      ))}
    </section>
  );
}
