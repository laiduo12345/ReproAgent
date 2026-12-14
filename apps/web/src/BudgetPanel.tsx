import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Gauge } from "lucide-react";
import { ApiRequestError } from "./api/client";
import { settings, type Defaults } from "./api/model-settings";
import { Button, ErrorNotice, Panel, Skeleton } from "./components";

const fields = [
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

const queryKey = ["settings", "defaults"];

export function BudgetPanel() {
  const [written, setWritten] = useState<number | null>(null);
  const query = useQuery({
    queryKey, queryFn: ({ signal }) => settings.defaults(signal), retry: false,
    refetchOnWindowFocus: false,
  });
  return (
    <Panel title="新任务默认配额" subtitle="建单时生效，已有任务保持原值" icon={<Gauge className="size-4" />} accentBar>
      {query.isError ? <ErrorNotice message="未能读取默认配额。" retry={() => void query.refetch()} />
        : query.data ? <BudgetForm key={query.data.revision} saved={query.data} written={written} onSave={setWritten} /> : <Skeleton />}
    </Panel>
  );
}

function BudgetForm({ saved, written, onSave }: {
  saved: Defaults; written: number | null; onSave: (revision: number) => void;
}) {
  const client = useQueryClient();
  const [error, setError] = useState("");
  const [dirty, setDirty] = useState(false);
  const save = useMutation({
    mutationFn: (budget: Defaults["budget"]) => settings.saveDefaults(saved.revision, budget),
    retry: false,
    onSuccess: (response) => {
      onSave(response.revision);
      client.setQueryData(queryKey, response);
      return client.invalidateQueries({ queryKey });
    },
  });
  const conflict = save.error instanceof ApiRequestError && save.error.status === 409;

  function submit(form: FormData) {
    const budget = { ...saved.budget };
    for (const [name, label, places] of fields) {
      const text = String(form.get(name) ?? "").trim();
      if (!text && name === "max_cost_usd_micros") {
        budget[name] = null;
        continue;
      }
      const value = parseUnits(text, places);
      if (!Number.isSafeInteger(value) || (places === 3 && !value)) {
        const limit = places === 3 ? "正数，最多三位小数" : places === 6 ? "非负数，最多六位小数" : "非负整数";
        setError(label + "应为" + limit + "，换算结果须在安全整数范围内。");
        return;
      }
      budget[name] = value;
    }
    save.mutate(budget);
  }
  return (
    <form className="space-y-4 text-xs" onSubmit={(event) => {
      event.preventDefault();
      if (!save.isPending && !conflict) submit(new FormData(event.currentTarget));
    }} onChange={() => { setDirty(true); setError(""); if (save.isError && !conflict) save.reset(); }}>
      <fieldset disabled={save.isPending || conflict} className="grid grid-cols-2 gap-4 sm:grid-cols-3 xl:grid-cols-6">
        {fields.map(([name, label, places]) => {
          const value = saved.budget[name];
          return (
            <label key={name}>{label}
              <input className="settings-input tabular-nums" name={name}
                inputMode={places ? "decimal" : "numeric"}
                defaultValue={value == null ? "" : formatUnits(value, places)}
                placeholder={name === "max_cost_usd_micros" ? "未设置" : undefined} />
            </label>
          );
        })}
      </fieldset>
      {error && <ErrorNotice message={error} />}
      {save.isError && <ErrorNotice message={conflict ? "配额已变化，请重新读取后核对。" : "保存失败，请稍后重试。"}
        retry={conflict ? () => void client.invalidateQueries({ queryKey }) : undefined} />}
      <div className="flex flex-wrap items-center justify-between gap-3 border-t border-border pt-3">
        <p className="text-ink-secondary">费用留空表示未设上限，填 0 表示无费用额度。</p>
        <div className="flex items-center gap-3">
          {!dirty && saved.revision === written && <span role="status" className="text-emerald-300">已保存 · v{saved.revision}</span>}
          <Button variant="primary" type="submit" size="sm" disabled={save.isPending || conflict || !dirty}>
            {save.isPending ? "保存中…" : "保存默认配额"}
          </Button>
        </div>
      </div>
    </form>
  );
}

function formatUnits(value: number, places: number) {
  if (!places) return String(value);
  const digits = String(value).padStart(places + 1, "0");
  const fraction = digits.slice(-places).replace(/0+$/, "");
  return digits.slice(0, -places) + (fraction ? "." + fraction : "");
}
