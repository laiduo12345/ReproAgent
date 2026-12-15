import { useLayoutEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router-dom";
import { api } from "./api/client";
import type { Schema } from "./api/contracts";
import { sameVersion } from "./api/report";
import { Button } from "./components";
import { Dialog } from "./Dialog";
import { useOutboundConsent } from "./OutboundConsent";

type Action = "rerun" | "clone";

export function RunActions({ task, run, pinRun }: {
  task: Schema["TaskDetail"]; run: Schema["RunSummary"]; pinRun?: () => void;
}) {
  const [action, setAction] = useState<Action>();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const intent = useRef({ id: "", revision: 0 });
  const active = useRef(false);
  const navigate = useNavigate();
  const client = useQueryClient();
  const { ask, consentDialog } = useOutboundConsent("任务", action === "clone");
  useLayoutEffect(() => {
    active.current = true;
    return () => { active.current = false; };
  }, []);
  const pkg = run.package_version;
  const goal = run.goal_version;
  if (!pkg || !goal || run.task_id !== task.id) return null;
  const canRerun = ["COMPLETED", "FAILED", "CANCELLED"].includes(task.status) &&
    ["FINISHED", "FAILED", "CANCELLED"].includes(run.status) &&
    sameVersion(task.package_version, pkg) && sameVersion(task.goal_version, goal);

  function open(kind: Action) {
    // A successful POST with a lost receipt can change latest_run_id before the user retries.
    pinRun?.();
    intent.current = { id: crypto.randomUUID(), revision: task.revision };
    setAction(kind);
    setError("");
  }
  async function confirm() {
    if (!action || !pkg || !goal || busy) return;
    const command = { command_id: intent.current.id, expected_revision: intent.current.revision, package_version: pkg };
    setBusy(true);
    setError("");
    try {
      const receipt = action === "rerun"
        ? await api.rerun(task.id, run.run_id, command)
        : await api.clone(task.id, { ...command, source_run_id: run.run_id, goal_version: goal }, ask);
      if (active.current) {
        setAction(undefined);
        navigate(`/tasks/${encodeURIComponent(receipt.task_id)}/${action === "clone" ? "chat" : "execution"}`);
      }
    } catch (e) {
      setError(e instanceof Error ? e.message : "未收到回执，请核对状态后重试。");
    } finally {
      for (const key of ["task", "runs", "progress", "budget"]) {
        void client.invalidateQueries({ queryKey: [key, task.id] });
      }
      void client.invalidateQueries({ queryKey: ["tasks"] });
      void client.invalidateQueries({ queryKey: ["dashboard"] });
      setBusy(false);
    }
  }

  return <div className="mt-3 flex flex-wrap items-center gap-2">
    {run.source_run_id && <Link className="mr-auto text-indigo-300 underline"
      to={`?run=${encodeURIComponent(run.source_run_id)}`}>来源运行 · {run.source_run_id}</Link>}
    {canRerun && <Button size="sm" onClick={() => open("rerun")}>重跑此版本</Button>}
    <Button size="sm" variant="ghost" onClick={() => open("clone")}>克隆任务</Button>
    {action && <Dialog title={action === "rerun" ? "重跑已确认的资料包" : "创建独立任务草稿"}
      onDismiss={() => { if (!busy) setAction(undefined); }}>
      <p className="text-sm [overflow-wrap:anywhere]">目标 v{goal.version} · 资料包 v{pkg.version} · {run.run_id}</p>
      {action === "rerun" ? <>
        <p>按原判据和执行权限创建新运行，历史报告保留。重跑消耗原任务的剩余额度，可能产生费用。</p>
        <p className="text-xs text-ink-secondary [overflow-wrap:anywhere]">已选方案 · {run.selected_candidate_ids.join("、")}</p>
      </> : <p>复制目标和可用输入，使用当前默认预算。新任务需要重新确认，不继承原任务的授权和账单。</p>}
      {error && <p role="alert" className="text-amber-200">{error}</p>}
      <div className="flex flex-wrap justify-end gap-2">
        <Button size="sm" variant="ghost" disabled={busy} onClick={() => setAction(undefined)}>返回</Button>
        <Button size="sm" disabled={busy} onClick={() => void confirm()}>
          {busy ? "正在提交…" : action === "rerun" ? "确认重跑" : "创建克隆"}
        </Button>
      </div>
    </Dialog>}
    {consentDialog}
  </div>;
}
