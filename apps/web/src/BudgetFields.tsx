import type { Schema } from "./api/contracts";

type Limits = Schema["BudgetLimits"];

export const budgetFields = [
  ["max_search_rounds", "搜索轮次", 0],
  ["max_iterations", "迭代次数", 0],
  ["max_execution_ms", "执行时限（秒）", 3],
  ["sandbox_ttl_ms", "沙箱 TTL（秒）", 3],
  ["max_tokens", "Token 上限", 0],
  ["max_cost_usd_micros", "费用上限（美元）", 6],
] as const;

// Convert the decimal text directly, without rounding fractional seconds or microdollars.
function parseUnits(value: string, places: number) {
  if (!/^\d+(\.\d+)?$/.test(value)) return NaN;
  const [whole, fraction = ""] = value.split(".");
  if (fraction.length > places) return NaN;
  return Number(whole + fraction.padEnd(places, "0"));
}

export function formatUnits(value: number, places: number) {
  if (!places) return String(value);
  const digits = String(value).padStart(places + 1, "0");
  const fraction = digits.slice(-places).replace(/0+$/, "");
  return digits.slice(0, -places) + (fraction ? "." + fraction : "");
}

export function readBudget(form: FormData, initial: Limits, extend = false): Limits {
  const budget = { ...initial };
  let increased = false;
  for (const [name, label, places] of budgetFields) {
    const old = initial[name];
    if (extend && (name === "sandbox_ttl_ms" || old == null)) continue;
    const text = String(form.get(name) ?? "").trim();
    if (!extend && !text && name === "max_cost_usd_micros") {
      budget[name] = null;
      continue;
    }
    const value = parseUnits(text, places);
    if (!Number.isSafeInteger(value) || (places === 3 && !value)) {
      const limit = places === 3 ? "正数，最多三位小数" : places === 6 ? "非负数，最多六位小数" : "非负整数";
      throw new Error(label + "应为" + limit + "，换算结果须在安全整数范围内。");
    }
    if (extend && old != null && value < old) throw new Error(label + "不能低于原上限。");
    if (old != null && value > old) increased = true;
    budget[name] = value;
  }
  if (extend && !increased) throw new Error("请提高耗尽维度的上限并保留足够余额。");
  return budget;
}

export function BudgetFields({ limits, extend = false }: { limits: Limits; extend?: boolean }) {
  return budgetFields.map(([name, label, places]) => {
    const value = limits[name];
    const locked = extend && (name === "sandbox_ttl_ms" || value == null);
    const original = value == null ? "" : formatUnits(value, places);
    return (
      <label className="min-w-0" key={name}>{label}
        {extend && <span className="ml-1 text-ink-secondary">{locked ? "不可更改" : "原 " + original}</span>}
        <input className="settings-input tabular-nums" name={name} aria-label={label}
          inputMode={places ? "decimal" : "numeric"} readOnly={locked}
          defaultValue={original} placeholder={name === "max_cost_usd_micros" ? "未设置" : undefined} />
      </label>
    );
  });
}
