import { formatUnits } from "./display";
import { runNumber } from "./run-labels";
import { useState } from "react";
import { Gauge } from "lucide-react";
import { useSearchParams } from "react-router-dom";
import { amount, Charges, useBudget, useBillRuns } from "./Billing";
import type { Schema } from "./api/contracts";
import { Button, ErrorNotice, Skeleton } from "./components";
import { Dialog } from "./Dialog";

const labels = {
  search_rounds: "搜索轮次", iterations: "迭代", execution_ms: "执行时间（秒）",
  record_bytes: "运行记录（MiB）", tokens: "Token", cost_usd_micros: "费用（美元）",
};

const columns = ["上限", "预留", "已用", "剩余"];

export function TaskBudget({ task }: { task: Schema["TaskDetail"] }) {
  const [open, setOpen] = useState(false);
  const [params] = useSearchParams();
  const [filter, setFilter] = useState(false);
  const run = params.get("run") || task.latest_run_id;
  const scope = filter && run ? run : undefined;
  const query = useBudget(task, scope, open);
  const data = query.data;
  const runs = useBillRuns(task, open && !!run);
  return <>
    <Button size="sm" variant="ghost" role="menuitem" aria-label="任务预算" onClick={() => setOpen(true)}>
      <Gauge className="size-4" />任务预算
    </Button>
    {open && <Dialog title="任务预算" onDismiss={() => setOpen(false)}>
      <p className="text-xs text-ink-secondary">下表始终统计整个任务，已用包含预估结算。筛选只影响下方明细。外发请求次数单独受授权限制。</p>
      {query.isError ? <>
        <ErrorNotice message="无法读取账单。" retry={() => void query.refetch()} />
        {scope && <Button size="sm" onClick={() => setFilter(false)}>查看整个任务</Button>}
      </>
        : !data ? <Skeleton /> : <>
          <table className="block w-full text-right text-xs tabular-nums min-[540px]:table">
            <thead className="max-[540px]:sr-only">
              <tr>{["维度", ...columns].map(h =>
                <th scope="col" key={h} className="pb-2 pl-2 first:pl-0 first:text-left">{h}</th>)}</tr>
            </thead>
            <tbody className="block min-[540px]:table-row-group">{(Object.keys(labels) as (keyof typeof labels)[]).map(key => {
              const limit = data.limits[`max_${key}`];
              const value = (n?: number | null) => {
                if (n == null) return "未知";
                if (key === "record_bytes") return (n / 2 ** 20).toLocaleString(undefined, {maximumFractionDigits: 3});
                if (key === "execution_ms") return formatUnits(n, 3);
                if (key === "cost_usd_micros") return formatUnits(n, 6);
                return amount(n);
              };
              const amounts = [
                limit == null ? "未设" : value(limit), value(data.reserved[key]), value(data.used[key]),
                limit == null ? "—" : value(data.remaining[key]),
              ];
              return <tr key={key} className="grid grid-cols-2 gap-x-5 gap-y-1.5 border-t border-border py-2 min-[540px]:table-row">
                <th scope="row" className="col-span-2 text-left font-medium min-[540px]:py-2">{labels[key]}</th>
                {amounts.map((text, i) => <td key={columns[i]} className="flex justify-between gap-1 wrap-anywhere min-[540px]:table-cell min-[540px]:pl-2">
                  <span aria-hidden="true" className="shrink-0 text-ink-secondary min-[540px]:hidden">{columns[i]}</span>
                  <span>{text}</span>
                </td>)}
              </tr>;
            })}</tbody>
          </table>
          {data.exhausted.length > 0 && <p className="text-xs text-amber-200">额度不足 · {data.exhausted.map(k => k === "requests" ? "外发请求" : labels[k]).join("、")}</p>}
          <div className="flex items-center justify-between text-xs">
            <strong>账单明细</strong>
            {run && <label><input type="checkbox" checked={filter} onChange={(e) => setFilter(e.target.checked)} /> 仅看所选运行</label>}
            <Button size="sm" variant="ghost" onClick={() => void query.refetch()}>刷新</Button>
          </div>
          {scope && <p className="break-all text-xs text-ink-secondary">{runNumber(scope, runs)}</p>}
          <Charges runs={runs} charges={data.charges} />
        </>}
    </Dialog>}
  </>;
}
