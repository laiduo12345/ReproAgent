import type { Schema } from "../api/contracts";
import { createdAt } from "./pandas";

const empty = { record_bytes: 0, search_rounds: 0, iterations: 0, execution_ms: 0, tokens: 0, cost_usd_micros: 0 };

export function demoBudget(limits: Schema["BudgetLimits"], finished: string[], run_id: string | null): Schema["TaskBudget"] {
  const charges: Schema["Charge"][] = [];
  function record(run: string | null, category: Schema["Charge"]["category"], usage: Partial<Schema["Amounts"]>,
    elapsed_ms: number, timing?: { download_ms: number; scheduling_ms: number }) {
    const id = (run ?? "research") + "-" + category;
    const reserved_at = Date.parse(createdAt) + charges.length * 5000;
    charges.push({
      category, run_id: run, reservation_id: id, operation_id: id, status: "settled",
      measurement: category === "model" ? "estimated" : "actual",
      estimate_basis: category === "model" ? "宿主费率 0.1 美元/百万 Token" : null,
      amounts: { ...empty, ...usage }, reserved_at, settled_at: reserved_at + elapsed_ms,
      elapsed_ms, download_ms: null, scheduling_ms: null, ...timing,
    });
  }
  record(null, "search", { search_rounds: 1 }, 250);
  finished.forEach((run, i) => {
    record(run, "model", { tokens: 200, cost_usd_micros: 20 }, 410);
    const execution_ms = i ? 1200 : 3200;
    record(run, "compute", { iterations: 2, execution_ms }, execution_ms,
      { download_ms: i ? 0 : 2000, scheduling_ms: 80 });
  });
  const used = { ...empty };
  const remaining: Schema["Amounts"] = { ...empty };
  const exhausted: Schema["TaskBudget"]["exhausted"] = [];
  for (const k of Object.keys(empty) as (keyof typeof empty)[]) {
    used[k] = charges.reduce((n, c) => n + (c.amounts[k] ?? 0), 0);
    const limit = k === "record_bytes" ? limits.max_record_bytes ?? 2 ** 30 : limits[`max_${k}`];
    if (limit == null) remaining.cost_usd_micros = null;
    else remaining[k] = Math.max(0, limit - used[k]);
    if (remaining[k] === 0) exhausted.push(k);
  }
  return { task_id: "demo-8", run_id, limits, used, reserved: empty, remaining, exhausted,
    charges: charges.filter(c => !run_id || c.run_id === run_id) };
}
