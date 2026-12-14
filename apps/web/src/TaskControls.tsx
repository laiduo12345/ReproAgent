import { useRef, useState } from "react";
import { SlidersHorizontal } from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import { api, ApiRequestError } from "./api/client";
import type { Schema } from "./api/contracts";
import { Button } from "./components";
import { Dialog } from "./Dialog";

type Action = Schema["Controls"]["allowed_actions"][number];
const labels = { pause: "暂停任务", resume: "恢复任务", cancel: "确认取消任务" };

export function TaskControls({ task }: { task: Schema["TaskDetail"] }) {
  const client = useQueryClient();
  const [open, setOpen] = useState(false);
  const [retain, setRetain] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const intent = useRef({ fingerprint: "", id: "" });
  const controls = task.controls;
  if (!controls || (!controls.allowed_actions.length && !controls.pending_action)) return null;
  const point = controls.checkpoint;
  const pending = controls.pending_action;

  async function submit(action: Action) {
    if (busy) return;
    const fingerprint = JSON.stringify([task.id, task.revision, action, retain]);
    if (intent.current.fingerprint !== fingerprint) intent.current = { fingerprint, id: crypto.randomUUID() };
    setBusy(true);
    setError("");
    try {
      await api.control(task.id, action, {
        expected_revision: task.revision, command_id: intent.current.id,
        ...(action === "cancel" ? { retention_policy: retain ? "retain_until_ttl" : "destroy_on_stop" } : {}),
      });
      setOpen(false);
      setRetain(false);
    } catch (failure) {
      setError(failure instanceof ApiRequestError ? failure.message : "未收到操作结果，请核对状态后重试。");
    } finally {
      await Promise.all(["task", "tasks", "dashboard", "progress", "sandboxes", "runs"].map((key) =>
        client.invalidateQueries({ queryKey: [key] })));
      setBusy(false);
    }
  }

  return <>
    <Button size="sm" variant="ghost" aria-label="任务控制" title="任务控制" onClick={() => setOpen(true)}>
      <SlidersHorizontal className="size-4" />
      {pending && <span className="text-amber-200">{pending === "pause" ? "等待暂停" : "等待停止"}</span>}
    </Button>
    {open && <Dialog title="任务控制" onDismiss={() => setOpen(false)}>
      <p className="text-sm font-medium [overflow-wrap:anywhere]">{task.title} · v{task.revision}</p>
      {pending === "pause" && <p>已请求暂停，等待当前阶段保存结果。期间仍可能产生费用。</p>}
      {pending === "cancel" && <p>作业已撤销，正在等待工作进程或沙箱停止。请勿重复提交。</p>}
      {point && <p className="text-xs leading-6 text-ink-secondary">
        将恢复{controls.resume_stage === "RESEARCHING" ? "研究" : "执行"}阶段，
        {point.boundary === "dispatch" ? "从排队位置继续" : "发布已保存的阶段结果"}。
        断点有效至 {new Date(point.expires_at).toLocaleString()}。
      </p>}
      {controls.allowed_actions.includes("pause") && <p className="text-xs text-ink-secondary">
        排队任务立即暂停。运行中的任务在本阶段结束时暂停，期间仍可能产生费用。
      </p>}
      <div className="flex gap-2">
        {controls.allowed_actions.filter((action) => action !== "cancel").map((action) =>
          <Button key={action} size="sm" disabled={busy} onClick={() => void submit(action)}>{labels[action]}</Button>)}
      </div>
      {controls.allowed_actions.includes("cancel") && <section className="space-y-3 border-t border-border pt-4 text-xs">
        <p>取消后不能恢复，将释放本任务的沙箱。已发布的报告和历史证据保留。</p>
        <label className="flex items-center gap-2"><input type="checkbox" disabled={busy} checked={retain}
          onChange={(e) => setRetain(e.target.checked)} />允许保留已停止的容器至原定期限，超时或失联仍强制清理</label>
        <Button size="sm" disabled={busy} onClick={() => void submit("cancel")}>{labels.cancel}</Button>
      </section>}
      {error && <p role="alert" className="text-xs text-amber-200">{error}</p>}
    </Dialog>}
  </>;
}
