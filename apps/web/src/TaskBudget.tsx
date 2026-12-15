import { useState } from "react";
import { Gauge } from "lucide-react";
import { useSearchParams } from "react-router-dom";
import { amount, Charges, useBudget } from "./Billing";
import type { Schema } from "./api/contracts";
import { Button, ErrorNotice, Skeleton } from "./components";
import { Dialog } from "./Dialog";

const labels = {
  search_rounds: "搜索轮次", iterations: "迭代", execution_ms: "执行时间 (ms)",
  tokens: "Token", cost_usd_micros: "费用 (微美元)",
};

export function TaskBudget({ task }: { task: Schema["TaskDetail"] }) {
  const [open, setOpen] = useState(false);
  const [params] = useSearchParams();
  const [filter, setFilter] = useState(false);
  const run = params.get("run") || task.latest_run_id;
  const scope = filter && run ? run : undefined;
  const query = useBudget(task, scope, open);
  const data = query.data;
  return <>
    <Button size="sm" variant="ghost" aria-label="任务预算" title="任务预算" onClick={() => setOpen(true)}>
      <Gauge className="size-4" />
    </Button>
    {open && <Dialog title="任务预算" onDismiss={() => setOpen(false)}>
      <p className="text-xs text-ink-secondary">下表始终统计整个任务，已用包含预估结算。筛选只影响下方明细。外发请求次数单独受授权限制。</p>
      {query.isError ? <>
        <ErrorNotice message="无法读取账单。" retry={() => void query.refetch()} />
        {scope && <Button size="sm" onClick={() => setFilter(false)}>查看整个任务</Button>}
      </>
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
          {scope && <p className="break-all text-xs text-ink-secondary">运行 {scope}</p>}
          <Charges charges={data.charges} />
        </>}
    </Dialog>}
  </>;
}
