import { formatDuration, formatFileSize, formatUnits, formatUSD } from "./display";
import { runNumber } from "./run-labels";
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { api } from "./api/client";
import type { Schema } from "./api/contracts";
import { Button, ErrorNotice, Skeleton } from "./components";

type Charge = Schema["Charge"];
type Task = Schema["TaskDetail"];
const categories = { model: "模型", search: "检索", compute: "计算" };
const measurements = { actual: "实际", estimated: "预估", reserved: "预留中" };
const keys = <T extends object>(value: T) => Object.keys(value) as (keyof T)[];
export const amount = (n: number | null | undefined) => n == null ? "未知" : n.toLocaleString();

export function useBudget(task: Task, scope?: string, enabled = true) {
  return useQuery({
    queryKey: ["budget", task.id, scope, task.revision],
    queryFn: async ({ signal }) => {
      const data = await api.budget(task.id, scope, signal);
      if (data.task_id !== task.id || data.run_id !== (scope ?? null) ||
          (scope && data.charges.some(c => c.run_id !== scope))) {
        throw new Error("账单与任务或运行不匹配。");
      }
      return data;
    },
    enabled, retry: false, gcTime: 0,
  });
}

export function useBillRuns(task: Task, enabled: boolean) {
  const history = useQuery({
    queryKey: ["runs", task.id, task.latest_run_id, task.status],
    queryFn: ({ signal }) => api.runs(task.id, signal),
    enabled, retry: false, staleTime: 30_000,
  });
  return history.data?.filter(run => run.task_id === task.id) ?? [];
}

// Old ledger entries store the original human-readable rate in their audit text.
function estimateBasis(text: string) {
  return text.replace(/(宿主费率|模型估算费率) (\d+) 微美元\/千 Token/g,
    (_, source, price) => source + " " + formatUnits(Number(price), 3) + " 美元/百万 Token");
}

function measurement(c: Charge) {
  return c.status === "reserved" ? "reserved" : c.measurement;
}

function usage(entries: Charge[]) {
  const total = (key: keyof Schema["Amounts"]) =>
    entries.reduce((n, c) => n + (c.amounts[key] ?? 0), 0);
  const cost = entries.some(c => c.amounts.cost_usd_micros == null)
    ? "费用未知" : formatUSD(total("cost_usd_micros"));
  switch (entries[0].category) {
    case "model": return amount(total("tokens")) + " Token · " + cost;
    case "search": return amount(total("search_rounds")) + " 轮检索 · " + cost;
    case "compute": return (total("record_bytes") ? formatFileSize(total("record_bytes")) + " 运行记录 · " : "") +
      amount(total("iterations")) + " 次迭代 · 执行 " + formatDuration(total("execution_ms")) + " · " + cost;
  }
}

// Iteration debits have no clock. Only workflow records carry these timings.
function timings(charges: Charge[]) {
  const workflows = charges.filter(c => c.category === "compute" && c.status === "settled" &&
    (c.elapsed_ms != null || c.download_ms != null || c.scheduling_ms != null || c.amounts.execution_ms > 0));
  if (!workflows.length) return null;
  function duration(field: "download_ms" | "scheduling_ms" | "elapsed_ms") {
    if (workflows.some(c => c[field] == null)) return "未记录";
    return formatDuration(workflows.reduce((n, c) => n + c[field]!, 0));
  }
  return <p className="text-ink-secondary">
    环境下载 {duration("download_ms")} · 本地调度 {duration("scheduling_ms")} · 工作流耗时 {duration("elapsed_ms")}
  </p>;
}

export function Charges({ charges, runs }: { charges: Charge[]; runs: Schema["RunSummary"][] }) {
  if (!charges.length) return <p className="text-xs text-ink-secondary">暂无计费记录</p>;
  return <div className="space-y-2 text-xs leading-5 tabular-nums [overflow-wrap:anywhere]">
    {keys(categories).map(category => {
      const entries = charges.filter(c => c.category === category);
      return <div key={category} className="flex gap-3 border-t border-border pt-2">
        <strong className="shrink-0 font-medium">{categories[category]}</strong>
        <div>
          {!entries.length && <span className="text-ink-muted">暂无记录</span>}
          {keys(measurements).map(kind => {
            const group = entries.filter(c => measurement(c) === kind);
            return group.length ? <p key={kind}>
              <span className={kind === "actual" ? "text-emerald-300" : "text-amber-200"}>{measurements[kind]}</span>
              {" · "}{usage(group)}
            </p> : null;
          })}
        </div>
      </div>;
    })}
    <details>
      <summary className="cursor-pointer text-indigo-300">逐笔明细与计算依据（{charges.length}）</summary>
      <p className="my-2 text-ink-secondary">实际用量按服务或工作流记录，预估按各笔说明计算。预留尚未结算。检索与本机计算只计用量，未引入外部报价。工作流耗时包含内部调用，不能重复相加。</p>
      {timings(charges)}
      <ol className="max-h-72 divide-y divide-border overflow-y-auto">
        {charges.map(c => <li key={c.reservation_id} className="py-2">
          <p>{categories[c.category]} · {measurements[measurement(c)]} · {usage([c])}</p>
          <p className="text-ink-secondary">{c.run_id ? runNumber(c.run_id, runs) : "运行前"} · {new Date(c.reserved_at).toLocaleString()}
            {c.category !== "compute" && c.elapsed_ms != null && " · 耗时 " + formatDuration(c.elapsed_ms)}</p>
          {c.model_info && <p className="text-ink-secondary">
            {c.model_info.role === "research" ? "研究" : "执行"} · {c.model_info.provider} · {c.model_info.model}
            {c.model_info.model === "宿主默认" && !c.model_info.reported_model && " · 实际模型未知"}
            {c.model_info.reported_model && c.model_info.reported_model !== c.model_info.model &&
              " · 服务返回 " + c.model_info.reported_model}
            {c.model_info.prompt_tokens != null && " · 输入 " + amount(c.model_info.prompt_tokens)}
            {c.model_info.cached_prompt_tokens != null && "（含缓存 " + amount(c.model_info.cached_prompt_tokens) + "）"}
            {c.model_info.completion_tokens != null && " · 输出 " + amount(c.model_info.completion_tokens)}
            {c.model_info.reasoning_tokens != null && "（含推理 " + amount(c.model_info.reasoning_tokens) + "）"}
          </p>}
          {c.category === "model" && !c.model_info && <p className="text-ink-muted">模型未记录</p>}
          {timings([c])}
          {c.estimate_basis && <p>估算依据 · {estimateBasis(c.estimate_basis)}</p>}
          {c.reconciliation && <p>人工核销 · {c.reconciliation.reason}
            {c.reconciliation.worker_settled_at != null && " · 已按实际用量更新"}</p>}
        </li>)}
      </ol>
    </details>
  </div>;
}

export function RunBill({ task, runId, compare }: { task: Task; runId: string; compare?: string }) {
  const [all, setAll] = useState(false);
  const [open, setOpen] = useState(false);
  const bill = useBudget(task, all ? undefined : runId, open);
  const runs = useBillRuns(task, open);
  return <details className="space-y-2 rounded-xl border border-border bg-surface p-3 text-xs"
    open={open} onToggle={event => setOpen(event.currentTarget.open)}>
    <summary className="cursor-pointer font-medium">{compare ? compare + "账单" : "运行账单"}</summary>
    <div className="flex flex-wrap items-center justify-between gap-3">
      {!compare && <label><input type="checkbox" checked={all} onChange={e => setAll(e.target.checked)} /> 查看整个任务</label>}
      <Button size="sm" variant="ghost" onClick={() => void bill.refetch()}>刷新</Button>
    </div>
    {bill.isError ? <ErrorNotice message="无法读取账单。" retry={() => void bill.refetch()} />
      : bill.data ? <Charges runs={runs} charges={bill.data.charges} /> : <Skeleton />}
  </details>;
}
