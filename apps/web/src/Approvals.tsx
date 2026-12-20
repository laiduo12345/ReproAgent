import { requestId } from "./lan";
import { useEffect, useRef, useState } from "react";
import { useMutation, useIsMutating, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { ListChecks } from "lucide-react";
import { api, ApiRequestError } from "./api/client";
import type { Schema } from "./api/contracts";
import { ApprovalContext } from "./ApprovalContext";
import { Button, ErrorNotice, Skeleton } from "./components";
import { Dialog } from "./Dialog";

type Item = Schema["Approval"];
type Action = Schema["DecisionInput"]["action"];
const actions = { allow: "允许本次", deny: "拒绝", extend: "同意", retry: "重试", abandon: "放弃",
  request_revision: "要求换版" };
const names = { sandbox_operation: "沙箱操作", budget_exhausted: "追加预算", plan_change: "方案变更", recovery_uncertain: "恢复决策" };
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
    enabled: open || !["CANCELLING", "CANCELLED", "PAUSED"].includes(task.status),
    retry: false, refetchInterval: open || active || task.clarification_id ? 2000 : false,
  });
  useEffect(() => {
    function showBudget(event: Event) {
      if ((event as CustomEvent<string>).detail === task.id) {
        event.preventDefault();
        setOpen(true);
        void query.refetch();
      }
    }
    window.addEventListener("reproagent:budget", showBudget);
    return () => window.removeEventListener("reproagent:budget", showBudget);
  }, [task.id, query.refetch]);
  const items = query.data ?? [];
  const pending = items.filter(i => status(i, task.revision) === "pending");
  const exhaustion = pending.find(item => item.source === "budget_exhausted")?.request_id;
  const notified = useRef<string | undefined>(undefined);
  useEffect(() => {
    if (exhaustion && notified.current !== exhaustion) {
      notified.current = exhaustion;
      setOpen(true);
    }
  }, [exhaustion]);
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
        {exhaustion ? "预算不足" : "人工审批"}
        {pending.length > 0 && <span className="ml-1.5 inline-block min-w-4 rounded-full bg-amber-300 px-1 text-center text-[11px] font-semibold text-canvas tabular-nums">
          {pending.length}
        </span>}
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
  const budget = item.source === "budget_exhausted";
  const intent = useRef({ fingerprint: "", id: "" });
  const state = status(item, revision);
  const requests = item.request_budget;
  const actionName = (action: Action) => actions[action];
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
        ...["task", "goal", "plan", "budget", "approvals", "research-versions", "progress", "runs", "consent", "model-selection"].map(key =>
          client.invalidateQueries({ queryKey: [key, item.task_id] })),
        client.invalidateQueries({ queryKey: ["tasks"] }),
        client.invalidateQueries({ queryKey: ["dashboard"] }),
      ]);
    },
  });

  function decide(action: Action) {
    if ((!budget && !reason.trim()) || client.isMutating({ mutationKey }) || status(item, revision) !== "pending") return;
    setMessage("");
    const input: Omit<Schema["DecisionInput"], "command_id"> = {
      action, expected_revision: item.revision, ...(!budget && { reason: reason.trim() }),
    };
    const fingerprint = JSON.stringify(input);
    if (intent.current.fingerprint !== fingerprint) intent.current = { fingerprint, id: requestId() };
    submit.mutate({ ...input, command_id: intent.current.id });
  }

  return <section className="space-y-3 border-b border-border pb-4 text-xs leading-5 [overflow-wrap:anywhere]">
    <h3 className="text-sm font-medium">{requests ? "外发请求额度" : names[item.source]} · {states[state]}</h3>
    <p className="whitespace-pre-wrap rounded-lg bg-hover p-3">{item.reason}</p>
    <ApprovalContext item={item} pending={state === "pending"} />
    {state === "resolved" && item.decision && <p>{actionName(item.decision)} · {item.decision_reason}
      {item.resumed_run_id && <> · 已创建新的运行 · <Link className="text-indigo-300 underline" onClick={close}
        to={`/tasks/${encodeURIComponent(item.task_id)}/report?run=${encodeURIComponent(item.resumed_run_id)}`}>
        查看新运行
      </Link></>}</p>}
    {state === "pending" && <form className="space-y-3" onSubmit={e => e.preventDefault()}>
      {requests && <p>拟将外发上限从 {requests.limit} 次增加至 {Math.min(2147483647, Math.max(requests.limit * 2, requests.minimum))} 次，已用次数保留。</p>}
      {!budget && <label className="block">决策理由
        <textarea className="settings-input min-h-16 py-2" disabled={busy} maxLength={1000}
          value={reason} onChange={e => setReason(e.target.value)} />
      </label>}
      <div className="flex flex-wrap justify-end gap-2">
        {item.allowed_actions.map(action => <Button size="sm" key={action}
          variant={action === "deny" || action === "abandon" ? "danger" : "primary"}
          disabled={busy || (!budget && !reason.trim())}
          onClick={() => decide(action)}>{actionName(action)}</Button>)}
      </div>
    </form>}
    {message && state === "pending" && <p role="alert" className="text-amber-200">{message}</p>}
  </section>;
}
