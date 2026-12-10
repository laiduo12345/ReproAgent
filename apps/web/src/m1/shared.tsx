import { useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { useNavigate } from "react-router-dom";
import type { Schema } from "../api/contracts";

export const fieldClass =
  "w-full rounded-lg border border-border-strong bg-elevated px-3 py-2 text-sm text-ink disabled:opacity-60";
export function Field({
  label,
  children,
}: {
  label: string;
  children: React.ReactNode;
}) {
  return (
    <label className="block space-y-1 text-xs text-ink-secondary">
      <span>{label}</span>
      {children}
    </label>
  );
}
export function Notice({ children }: { children: React.ReactNode }) {
  return (
    <p className="rounded-lg border border-indigo-400/30 bg-indigo-500/10 p-3 text-xs text-indigo-200">
      {children}
    </p>
  );
}
export function useRefresh(id: string) {
  const client = useQueryClient(),
    navigate = useNavigate();
  return async (task?: Schema["TaskDetail"], move = true) => {
    await Promise.all(
      [
        "task",
        "goal",
        "plan",
        "messages",
        "progress",
        "events",
        "telemetry",
        "tasks",
        "dashboard",
      ].map((key) =>
        client.invalidateQueries({
          queryKey: ["tasks", "dashboard"].includes(key) ? [key] : [key, id],
        }),
      ),
    );
    if (task && move) {
      if (
        task.status === "RESEARCHING" ||
        task.waiting_reason === "confirm_package"
      )
        navigate(`/tasks/${encodeURIComponent(id)}/research`);
      else if (task.status === "COMPLETED")
        navigate(`/tasks/${encodeURIComponent(id)}/report`);
      else if (task.latest_run_id)
        navigate(`/tasks/${encodeURIComponent(id)}/execution`);
    }
  };
}
export function useTextDraft(key: string) {
  const [text, setText] = useState(() => sessionStorage.getItem(key) ?? "");
  return [
    text,
    (value: string) => {
      sessionStorage.setItem(key, value);
      setText(value);
    },
  ] as const;
}
export function Budget({
  value,
  onChange,
  disabled = false,
}: {
  value: Schema["BudgetLimits"];
  onChange?: (value: Schema["BudgetLimits"]) => void;
  disabled?: boolean;
}) {
  return (
    <div className="grid grid-cols-2 gap-3">
      {(
        [
          ["max_search_rounds", "搜索轮次", 1, 0],
          ["max_iterations", "迭代上限", 1, 0],
          ["max_execution_ms", "执行时限（秒）", 1000, 1],
          ["max_tokens", "Token 上限", 1, 0],
          ["max_cost_usd_micros", "费用上限（美元，可空）", 1_000_000, 0],
          ["sandbox_ttl_ms", "沙箱 TTL（秒）", 1000, 1],
        ] as const
      ).map(([key, label, scale, min]) => (
        <Field key={key} label={label}>
          <input
            className={fieldClass}
            type="number"
            min={min}
            step={key === "max_cost_usd_micros" ? "0.000001" : "1"}
            required={key !== "max_cost_usd_micros"}
            disabled={disabled || !onChange}
            value={value[key] == null ? "" : value[key]! / scale}
            onChange={(event) =>
              onChange?.({
                ...value,
                [key]:
                  event.target.value === "" && key === "max_cost_usd_micros"
                    ? null
                    : Math.round(Number(event.target.value) * scale),
              })
            }
          />
        </Field>
      ))}
    </div>
  );
}
