import { useEffect, useRef, useState } from "react";
import { useMutation, useIsMutating, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { ListChecks } from "lucide-react";
import { api, ApiRequestError } from "./api/client";
import type { Schema } from "./api/contracts";
import { ApprovalContext } from "./ApprovalContext";
import { BudgetFields, readBudget } from "./BudgetFields";
import { Button, ErrorNotice, Skeleton } from "./components";
import { Dialog } from "./Dialog";

type Item = Schema["Approval"];
type Action = Schema["DecisionInput"]["action"];
const actions = { allow: "允许本次", deny: "拒绝", extend: "追加并重新开始", retry: "重试", abandon: "放弃",
  request_revision: "要求换版" };
const names = { codex: "Codex 请求", budget_exhausted: "追加预算", plan_change: "方案变更", recovery_uncertain: "恢复决策" };
const states = { pending: "待处理", resolved: "已处理", expired: "已过期", superseded: "已失效" };

function status(item: Item, revision: number) {
  if (item.status !== "pending") return item.status;
  if (item.revision !== revision) return "superseded";
  return item.expires_at != null && Date.now() >= item.expires_at ? "expired" : "pending";
}

export function Approvals({ task }: { task: Schema["TaskDetail"] }) {
  const [open, setOpen] = useState(false);
  const waiting = ["budget_exhausted", "recovery_uncertain", "plan_change"].includes(task.waiting_reason ?? "");
  const active = ["RESEARCHING", "EXECUTING"].includes(task.status);
  const query = useQuery({
    queryKey: ["approvals", task.id, task.revision],
    queryFn: ({ signal }) => api.approvals(task.id, signal),
    enabled: open || waiting || active,
    retry: false, refetchInterval: open || active ? 5000 : false,
  });
  const items = query.data ?? [];
  const pending = items.filter(i => status(i, task.revision) === "pending");
  const expires = Math.min(...pending.map(i => i.expires_at ?? Infinity));
  const [, updateClock] = useState(0);
  useEffect(() => {
    if (!Number.isFinite(expires)) return;
    const timer = window.setTimeout(() => updateClock(n => n + 1), Math.max(0, expires - Date.now()));
    return () => window.clearTimeout(timer);
  }, [expires]);
  return <>
    <Button variant="ghost" size="sm" aria-label="人工审批" title="人工审批" onClick={() => setOpen(true)}>
      <ListChecks className="size-4" />
      {(waiting || pending.length > 0) && <span className="text-amber-200" aria-live="polite">
        人工审批 {pending.length || ""}
      </span>}
    </Button>
    {open && <Dialog title="人工审批" onDismiss={() => setOpen(false)}>
      {query.isError ? <ErrorNotice message="未能读取审批记录。" retry={() => void query.refetch()} />
        : !query.data ? <Skeleton /> : !items.length ? <p>暂无审批请求</p>
        : items.map(item => <Decision key={item.request_id} item={item} revision={task.revision} close={() => setOpen(false)} />)}
    </Dialog>}
  </>;
}

function Decision({ item, revision, close }: { item: Item; revision: number; close: () => void }) {
  const client = useQueryClient();
  const [reason, setReason] = useState("");
  const [message, setMessage] = useState("");
  const form = useRef<HTMLFormElement>(null);
  const intent = useRef({ fingerprint: "", id: "" });
  const state = status(item, revision);
  const mutationKey = ["decision", item.task_id, item.request_id];
  const busy = useIsMutating({ mutationKey }) > 0;
  const submit = useMutation({
    mutationKey, retry: false,
    mutationFn: (input: Schema["DecisionInput"]) => api.decide(item.task_id, item.request_id, input),
    onSuccess: async record => {
      const queryKey = ["approvals", item.task_id, revision];
      await client.cancelQueries({ queryKey });
      client.setQueryData<Item[]>(queryKey, old => old?.map(i => i.request_id === item.request_id ? record : i));
    },
    onError: error => setMessage(error instanceof ApiRequestError ? error.message : "提交结果未知，请核实记录后重试。"),
    onSettled: async () => {
      await Promise.all([
        ...["task", "goal", "plan", "budget", "approvals", "research-versions", "progress", "runs"].map(key =>
          client.invalidateQueries({ queryKey: [key, item.task_id] })),
        client.invalidateQueries({ queryKey: ["tasks"] }),
        client.invalidateQueries({ queryKey: ["dashboard"] }),
      ]);
    },
  });

  function decide(action: Action) {
    if (!reason.trim() || client.isMutating({ mutationKey }) || status(item, revision) !== "pending") return;
    setMessage("");
    const input: Omit<Schema["DecisionInput"], "command_id"> = {
      action, reason: reason.trim(), expected_revision: item.revision,
    };
    if (action === "extend") {
      if (!item.current_budget || !form.current) return;
      try {
        input.limits = readBudget(new FormData(form.current), item.current_budget, true);
      } catch (error) {
        setMessage((error as Error).message);
        return;
      }
    }
    const fingerprint = JSON.stringify(input);
    if (intent.current.fingerprint !== fingerprint) intent.current = { fingerprint, id: crypto.randomUUID() };
    submit.mutate({ ...input, command_id: intent.current.id });
  }

  return <section className="space-y-3 border-b border-border pb-4 text-xs leading-5 [overflow-wrap:anywhere]">
    <h3 className="text-sm font-medium">{names[item.source]} · {states[state]}</h3>
    <p className="whitespace-pre-wrap rounded-lg bg-hover p-3">{item.reason}</p>
    <ApprovalContext item={item} pending={state === "pending"} />
    {state === "resolved" && item.decision && <p>{actions[item.decision]} · {item.decision_reason}
      {item.resumed_run_id && <> · 已创建新的运行 · <Link className="text-indigo-300 underline" onClick={close}
        to={`/tasks/${encodeURIComponent(item.task_id)}/report?run=${encodeURIComponent(item.resumed_run_id)}`}>
        查看新运行
      </Link></>}</p>}
    {state === "pending" && <form className="space-y-3" ref={form} onSubmit={e => e.preventDefault()}>
      {item.allowed_actions.includes("extend") && (item.current_budget ?
        <fieldset className="grid grid-cols-2 gap-3" disabled={busy}>
          <legend className="mb-2">填写新的任务总上限。已有消耗保留，重新开始可能产生额外费用。拒绝追加将终止任务。</legend>
          <BudgetFields limits={item.current_budget} extend />
        </fieldset> : <p>无法读取原上限，暂不能追加预算。</p>)}
      <label className="block">决策理由
        <textarea className="settings-input min-h-16 py-2" disabled={busy} maxLength={1000}
          value={reason} onChange={e => setReason(e.target.value)} />
      </label>
      <div className="flex flex-wrap justify-end gap-2">
        {item.allowed_actions.map(action => <Button size="sm" key={action}
          variant={action === "deny" || action === "abandon" ? "danger" : "primary"}
          disabled={busy || !reason.trim() || (action === "extend" && !item.current_budget)}
          onClick={() => decide(action)}>{actions[action]}</Button>)}
      </div>
    </form>}
    {message && state === "pending" && <p role="alert" className="text-amber-200">{message}</p>}
  </section>;
}
