import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Gauge } from "lucide-react";
import { useSearchParams } from "react-router-dom";
import { api } from "./api/client";
import type { Schema } from "./api/contracts";
import { Button, ErrorNotice, Skeleton } from "./components";
import { Dialog } from "./Dialog";

const labels = {
  search_rounds: "搜索轮次", iterations: "迭代", execution_ms: "执行时间 (ms)",
  tokens: "Token", cost_usd_micros: "费用 (微美元)",
};
const categories = { model: "模型", search: "检索", compute: "计算" };
const amount = (n: number | null | undefined) => n == null ? "未知" : n.toLocaleString();

export function TaskBudget({ task }: { task: Schema["TaskDetail"] }) {
  const [open, setOpen] = useState(false);
  const [params] = useSearchParams();
  const [filter, setFilter] = useState(false);
  const run = params.get("run") || task.latest_run_id;
  const scope = filter && run ? run : undefined;
  const query = useQuery({
    queryKey: ["budget", task.id, scope, task.revision],
    queryFn: ({ signal }) => api.budget(task.id, scope, signal),
    enabled: open, retry: false, gcTime: 0,
  });
  const data = query.data;
  return <>
    <Button size="sm" variant="ghost" aria-label="任务预算" title="任务预算" onClick={() => setOpen(true)}>
      <Gauge className="size-4" />
    </Button>
    {open && <Dialog title="任务预算" onDismiss={() => setOpen(false)}>
      <p className="text-xs text-ink-secondary">上限和剩余额度按整个任务计算。外发请求次数单独受授权限制。</p>
      {query.isError ? <ErrorNotice message="无法读取账单。" retry={() => void query.refetch()} />
        : !data ? <Skeleton /> : <>
          <table className="w-full text-right text-xs tabular-nums">
            <thead><tr>{["维度", "上限", "预留", "已用", "剩余"].map((h) =>
              <th key={h} className="pb-2 first:text-left">{h}</th>)}</tr></thead>
            <tbody>{(Object.keys(labels) as (keyof typeof labels)[]).map((key) => {
              const limit = data.limits[`max_${key}`];
              return <tr className="border-t border-border" key={key}>
                <td className="py-2 text-left">{labels[key]}</td>
                <td>{limit == null ? "未设" : amount(limit)}</td>
                <td>{amount(data.reserved[key])}</td><td>{amount(data.used[key])}</td>
                <td>{limit == null ? "—" : amount(data.remaining[key])}</td>
              </tr>;
            })}</tbody>
          </table>
          {data.exhausted.length > 0 && <p className="text-xs text-amber-200">额度不足 · {data.exhausted.map((k) => labels[k]).join("、")}</p>}
          <div className="flex items-center justify-between text-xs">
            <strong>账单明细</strong>
            {run && <label><input type="checkbox" checked={filter} onChange={(e) => setFilter(e.target.checked)} /> 仅看所选运行</label>}
            <Button size="sm" variant="ghost" onClick={() => void query.refetch()}>刷新</Button>
          </div>
          {!data.charges.length && <p className="text-xs text-ink-secondary">暂无计费记录</p>}
          {data.charges.map((c) => <div key={c.reservation_id} className="border-t border-border pt-2 text-xs leading-6">
            <p>{categories[c.category]} · {c.status === "reserved" ? "预留中" : c.measurement === "actual" ? "实测" : "估算"}
              {" · "}{amount(c.amounts.tokens)} Token · {amount(c.amounts.cost_usd_micros)} 微美元</p>
            <p className="text-ink-secondary">{c.run_id ?? "运行前"} · 耗时 {amount(c.elapsed_ms)} ms
              {c.scheduling_ms != null && ` · 调度 ${c.scheduling_ms} ms · 下载 ${amount(c.download_ms)} ms`}</p>
            {c.estimate_basis && <p>{c.estimate_basis}</p>}
          </div>)}
        </>}
    </Dialog>}
  </>;
}
