import { requestId } from "./lan";
import { useLayoutEffect, useRef, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router-dom";
import { api, ApiRequestError } from "./api/client";
import type { Schema } from "./api/contracts";
import { sameVersion } from "./api/report";
import { Button } from "./components";

type Action = "rerun" | "clone";

export function RunActions({ task, run, pinRun }: {
  task: Schema["TaskDetail"]; run: Schema["RunSummary"]; pinRun?: () => void;
}) {
  const [pending, setPending] = useState<Action>();
  const [retry, setRetry] = useState<{ action: Action; id: string; revision: number }>();
  const [error, setError] = useState("");
  const active = useRef(false);
  const navigate = useNavigate();
  const client = useQueryClient();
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

  async function submit(action: Action) {
    if (!pkg || !goal || pending) return;
    // A lost receipt may change latest_run_id. Keep the original command and source for a retry.
    pinRun?.();
    const intent = retry?.action === action ? retry : { action, id: requestId(), revision: task.revision };
    const command = { command_id: intent.id, expected_revision: intent.revision, package_version: pkg };
    setPending(action);
    setError("");
    try {
      const receipt = action === "rerun"
        ? await api.rerun(task.id, run.run_id, command)
        : await api.clone(task.id, { ...command, source_run_id: run.run_id, goal_version: goal });
      if (active.current) {
        setRetry(undefined);
        navigate(`/tasks/${encodeURIComponent(receipt.task_id)}/${action === "clone" ? "chat" : "execution"}`);
      }
    } catch (e) {
      setRetry(e instanceof ApiRequestError && e.status < 500 ? undefined : intent);
      setError(e instanceof Error ? e.message : "未收到回执，请核对状态后重试。");
    } finally {
      for (const key of ["task", "runs", "progress", "budget"]) {
        void client.invalidateQueries({ queryKey: [key, task.id] });
      }
      void client.invalidateQueries({ queryKey: ["tasks"] });
      void client.invalidateQueries({ queryKey: ["dashboard"] });
      setPending(undefined);
    }
  }

  return <div className="mt-3 flex flex-wrap items-center gap-2">
    {run.source_run_id && <Link className="mr-auto text-indigo-300 underline"
      to={`?run=${encodeURIComponent(run.source_run_id)}`}>查看来源运行</Link>}
    {(canRerun || retry?.action === "rerun") && <>
      <Button size="sm" disabled={!!pending} onClick={() => void submit("rerun")}>
        {pending === "rerun" ? "正在重跑…" : retry?.action === "rerun" ? "重试本次重跑" : "重跑此版本"}
      </Button>
      <span className="text-xs text-ink-secondary">沿用原权限，消耗任务剩余额度，可能产生费用</span>
    </>}
    <Button size="sm" variant="ghost" disabled={!!pending} onClick={() => void submit("clone")}
      title="复制目标和可用输入，使用当前默认模型和预算">
      {pending === "clone" ? "正在克隆…" : retry?.action === "clone" ? "重试克隆" : "克隆任务"}
    </Button>
    {error && <p role="alert" className="w-full text-xs text-amber-200">{error}</p>}
  </div>;
}
