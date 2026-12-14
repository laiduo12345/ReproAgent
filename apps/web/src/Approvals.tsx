import { useRef, useState } from "react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { ListChecks } from "lucide-react";
import { api, ApiRequestError } from "./api/client";
import type { Schema } from "./api/contracts";
import { Button, ErrorNotice, Skeleton } from "./components";
import { Dialog } from "./Dialog";

type Item = Schema["Approval"];
type Action = Schema["DecisionInput"]["action"];
const actions = { allow: "允许本次", deny: "拒绝", extend: "追加并重新开始", retry: "重试", abandon: "放弃",
  request_revision: "要求换版" };
const names = { codex: "Codex 请求", budget_exhausted: "追加预算", plan_change: "方案变更", recovery_uncertain: "恢复决策" };
const states = { pending: "待处理", resolved: "已处理", expired: "已过期", superseded: "已失效" };
const fields = { max_search_rounds: "搜索轮次", max_iterations: "迭代次数", max_execution_ms: "执行时限 (ms)",
  max_tokens: "Token", max_cost_usd_micros: "费用 (微美元)" };

export function Approvals({ task }: { task: Schema["TaskDetail"] }) {
  const [open, setOpen] = useState(false);
  const waiting = ["budget_exhausted", "recovery_uncertain", "plan_change"].includes(task.waiting_reason ?? "");
  const query = useQuery({
    queryKey: ["approvals", task.id, task.revision],
    queryFn: ({ signal }) => api.approvals(task.id, signal),
    enabled: open || waiting || ["RESEARCHING", "EXECUTING"].includes(task.status),
    retry: false, refetchInterval: open || ["RESEARCHING", "EXECUTING"].includes(task.status) ? 5000 : false,
  });
  const count = query.data?.filter((i) => i.status === "pending").length ?? 0;
  return <>
    <Button variant="ghost" size="sm" aria-label="人工审批" title="人工审批" onClick={() => setOpen(true)}>
      <ListChecks className="size-4" />{count > 0 && <span className="text-amber-200">{count}</span>}
    </Button>
    {open && <Dialog title="人工审批" onDismiss={() => setOpen(false)}>
      {query.isError ? <ErrorNotice message="未能读取审批记录。" retry={() => void query.refetch()} />
        : !query.data ? <Skeleton /> : !query.data.length ? <p>暂无审批请求</p>
        : query.data.map((item) => <Decision key={item.request_id} item={item} />)}
    </Dialog>}
  </>;
}

function Decision({ item }: { item: Item }) {
  const client = useQueryClient();
  const [reason, setReason] = useState("");
  const [amounts, setAmounts] = useState(item.current_budget);
  const [pending, setPending] = useState(false);
  const [message, setMessage] = useState("");
  const intent = useRef({ fingerprint: "", id: "" });

  async function decide(action: Action) {
    if (!reason.trim() || pending) return;
    const input = { action, reason: reason.trim(), expected_revision: item.revision,
      ...(action === "extend" ? { limits: amounts } : {}) };
    const fingerprint = JSON.stringify(input);
    if (intent.current.fingerprint !== fingerprint) intent.current = { fingerprint, id: crypto.randomUUID() };
    setPending(true);
    setMessage("");
    try {
      await api.decide(item.task_id, item.request_id, { ...input, command_id: intent.current.id });
    } catch (error) {
      setMessage(error instanceof ApiRequestError ? error.message : "提交结果未知，请核实记录后重试。");
    } finally {
      await Promise.all(["task", "tasks", "budget", "approvals", "dashboard"].map((key) =>
        client.invalidateQueries({ queryKey: [key] })));
      setPending(false);
    }
  }

  return <section className="space-y-3 border-b border-border pb-3 text-xs leading-5 [overflow-wrap:anywhere]">
    <h3 className="text-sm font-medium">{names[item.source]} · {states[item.status]} · v{item.revision}</h3>
    <p>{item.reason}</p>
    <p className="text-ink-secondary">{item.request_id}
      {item.expires_at && " · 截止 " + new Date(item.expires_at).toLocaleString()}</p>
    {item.requested_scope && <p>请求范围 {JSON.stringify(item.requested_scope)}</p>}
    {item.requested_budget && <p>申请上限 {JSON.stringify(item.requested_budget)}</p>}
    {item.artifacts.map((file) => <p key={file.artifact_id}>证据 {file.artifact_id} · SHA-256 {file.sha256}</p>)}
    {item.status === "resolved" && item.decision && <p>{actions[item.decision]} · {item.decision_reason}</p>}
    {item.status === "pending" && <>
      {item.source === "budget_exhausted" && amounts && <fieldset className="space-y-1" disabled={pending}>
        <legend>填写新的任务总上限。已有消耗保留，重新开始本阶段可能产生额外费用。</legend>
        {(Object.keys(fields) as (keyof typeof fields)[]).map((key) => amounts[key] != null &&
          <label className="flex items-center justify-between gap-2" key={key}>
            {fields[key]}（原 {item.current_budget?.[key]}）
            <input className="settings-input max-w-32" type="number" min={item.current_budget?.[key] ?? 0}
              value={amounts[key] ?? ""} onChange={(e) => setAmounts({ ...amounts, [key]: Number(e.target.value) })} />
          </label>)}
      </fieldset>}
      {item.source === "plan_change" && <p>变更需另行换版并确认，本次决议不会扩大权限。</p>}
      <label className="block">决策理由
        <textarea className="settings-input block w-full" disabled={pending} maxLength={1000}
          value={reason} onChange={(e) => setReason(e.target.value)} />
      </label>
      <div className="flex flex-wrap justify-end gap-2">
        {item.allowed_actions.map((action) => <Button size="sm" key={action}
          disabled={pending || !reason.trim()} onClick={() => void decide(action)}>{actions[action]}</Button>)}
      </div>
    </>}
    {message && <p role="alert" className="text-amber-200">{message}</p>}
  </section>;
}
