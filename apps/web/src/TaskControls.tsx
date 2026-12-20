import { requestId } from "./lan";
import { taskTitle } from "./display";
import { useRef, useState } from "react";
import { SlidersHorizontal } from "lucide-react";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiRequestError } from "./api/client";
import type { Schema } from "./api/contracts";
import { sandboxes, sandboxLabels } from "./api/resources";
import { Button, ErrorNotice, statusLabels } from "./components";
import { Dialog } from "./Dialog";

type Action = Schema["Controls"]["allowed_actions"][number];
const labels = { pause: "暂停任务", resume: "恢复任务", cancel: "确认取消任务" };

function TaskSandboxes({ task }: { task: Schema["TaskDetail"] }) {
  const query = useQuery({
    queryKey: ["sandboxes", task.id, task.revision], queryFn: ({ signal }) => sandboxes.list(signal),
    select: rows => rows.flatMap((row, index) => row.task_id === task.id && row.status !== "DESTROYED"
      ? [{ ...row, number: rows.length - index }] : []),
    retry: false, refetchInterval: 2000,
  });
  return <section className="space-y-2 text-xs [overflow-wrap:anywhere]">
    <h3 className="font-medium">本任务的沙箱</h3>
    {query.isError ? <ErrorNotice message="暂时无法核对沙箱及到期时间。" retry={() => void query.refetch()} />
      : !query.data ? <p>正在读取沙箱…</p>
      : !query.data.length ? <p className="text-ink-secondary">当前没有未释放的沙箱。</p>
      : query.data.map(row => <div key={row.sandbox_id} className="space-y-1 rounded-lg bg-canvas p-3">
        <p>{query.data.length > 1 && `沙箱 ${row.number} · `}{sandboxLabels[row.status]}
          {row.requested_action === "release" ? " · 等待释放" : row.requested_action === "stop" && " · 等待停止"}</p>
        <p className="text-ink-secondary">原定到期时间 {new Date(row.ttl_expires_at).toLocaleString()}</p>
        <p>{row.retention_policy === "retain_until_ttl" && row.requested_action !== "release"
          ? "当前策略允许停止后保留至到期" : "当前策略为停止后销毁"}</p>
      </div>)}
  </section>;
}

export function pendingControl(task: Schema["TaskDetail"]) {
  return task.status === "CANCELLING" ? "cancel" : task.controls?.pending_action;
}

export function TaskControls({ task, inline = false }: { task: Schema["TaskDetail"]; inline?: boolean }) {
  const client = useQueryClient();
  const [open, setOpen] = useState(false);
  const [retain, setRetain] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const intent = useRef({ fingerprint: "", id: "" });
  const controls = task.controls;
  const cancelled = task.status === "CANCELLED";
  const pending = pendingControl(task);
  if (!controls?.allowed_actions.length && !pending && !cancelled) return null;
  const point = controls?.checkpoint;
  const actions = controls?.allowed_actions ?? [];
  const canCancel = actions.includes("cancel") && pending !== "cancel";
  const policy = retain ? "retain_until_ttl" : "destroy_on_stop";

  async function submit(action: Action) {
    if (busy || !actions.includes(action)) return;
    const input = {
      expected_revision: task.revision,
      ...(action === "cancel" ? { retention_policy: policy } as const : {}),
    };
    const fingerprint = JSON.stringify([task.id, action, input]);
    if (intent.current.fingerprint !== fingerprint) intent.current = { fingerprint, id: requestId() };
    setBusy(true);
    setError("");
    try {
      const result = await api.control(task.id, action, { ...input, command_id: intent.current.id });
      // A retried command may replay a 202 after the worker has already finished.
      client.setQueryData<Schema["TaskDetail"]>(["task", task.id], current =>
        !current || current.revision > result.revision ? current : {
          ...current, revision: result.revision, controls: result.controls,
          status: result.status as Schema["TaskStatus"], waiting_reason: result.waiting_reason as Schema["WaitingReason"] | null,
        });
      setOpen(false);
      setRetain(false);
    } catch (failure) {
      setError(failure instanceof ApiRequestError ? failure.message : "未收到操作结果，请核对状态后重试。");
    } finally {
      await Promise.all([
        ...["task", "progress", "runs", "approvals"].map(key => client.invalidateQueries({ queryKey: [key, task.id] })),
        ...["tasks", "dashboard", "sandboxes"].map(key => client.invalidateQueries({ queryKey: [key] })),
      ]);
      setBusy(false);
    }
  }

  const title = inline ? "管理当前任务" : "任务控制";
  return <>
    <Button size="sm" role={inline || pending ? undefined : "menuitem"} variant={inline ? "secondary" : "ghost"} aria-label={title} title={title}
      onClick={() => { setError(""); setRetain(false); setOpen(true); }}>
      <SlidersHorizontal className="size-4" />
      {(inline || !pending) && title}
      {pending && <span className="text-amber-200">{pending === "pause" ? "等待暂停" : "等待停止"}</span>}
    </Button>
    {open && <Dialog title="任务控制" onDismiss={() => setOpen(false)}>
      <p className="text-sm font-medium [overflow-wrap:anywhere]">{taskTitle(task)} · {statusLabels[task.status]}</p>
      {pending === "pause" && <p>已请求暂停，等待当前阶段保存结果。期间仍可能产生费用。</p>}
      {pending === "cancel" && <p role="status">已撤销排队，正在等待工作进程或沙箱停止。
        {controls?.retention_policy === "retain_until_ttl" ? "允许停止后保留至原定到期时间。" : "停止后释放沙箱。"}</p>}
      {cancelled && <p>任务已取消，不能恢复。已发布的报告和历史证据保留。</p>}
      {point && <div className="text-xs leading-6 text-ink-secondary [overflow-wrap:anywhere]">
        <p>将恢复{controls.resume_stage === "RESEARCHING" ? "研究" : "执行"}阶段，
          {point.boundary === "dispatch" ? "从排队位置继续" : "发布已保存的阶段结果"}。</p>
        <p>断点有效至 {new Date(point.expires_at).toLocaleString()}。断点过期或校验失败需人工审批。</p>
      </div>}
      {actions.includes("pause") && <p className="text-xs text-ink-secondary">
        排队任务立即暂停。运行中的任务在本阶段结束时暂停，期间仍可能产生费用。
      </p>}
      {actions.filter(action => action !== "cancel").map(action =>
        <Button key={action} size="sm" disabled={busy} onClick={() => void submit(action)}>{labels[action]}</Button>)}
      <TaskSandboxes task={task} />
      {canCancel && <section className="space-y-3 border-t border-border pt-4 text-xs leading-5">
        <p>取消后不能恢复。排队作业会撤销，运行中的负载须等待停止。已发布的报告和历史证据保留。</p>
        <label className="flex items-center gap-2"><input type="checkbox" disabled={busy} checked={retain}
          onChange={e => setRetain(e.target.checked)} />允许保留已停止的容器至原定到期时间</label>
        <p className="text-ink-secondary">{retain
          ? "仅保留符合条件的已停止容器，超时、失联或已请求释放时仍会销毁。"
          : "停止后销毁本任务的沙箱，未归档的工作区内容将丢失。"}</p>
        <Button size="sm" variant="danger" disabled={busy} onClick={() => void submit("cancel")}>{labels.cancel}</Button>
      </section>}
      {error && <p role="alert" className="text-xs text-amber-200">{error}</p>}
    </Dialog>}
  </>;
}
