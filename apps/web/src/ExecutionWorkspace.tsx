import { useLayoutEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { FileDiff, FileText, PanelRight, RefreshCw, Terminal } from "lucide-react";
import { useQueryClient } from "@tanstack/react-query";
import { isMock } from "./api/client";
import type { Schema } from "./api/contracts";
import { Button, EmptyState, ErrorNotice } from "./components";
import { ExecutionTerminal } from "./ExecutionTerminal";
import { ReportDownload, RunChanges } from "./RunChanges";
import { ExecutionPipeline, RunDetailsPanel } from "./RunDetailsPanel";
import { useExecutionRun, type ExecutionRun } from "./useExecutionRun";
import { useWorkspace } from "./store";

type Task = Schema["TaskDetail"];

export function ExecutionWorkspace({ task }: { task: Task }) {
  const client = useQueryClient();
  const runId = task.latest_run_id;
  if (runId)
    return <RunWorkspace key={JSON.stringify([task.id, runId])} task={task} runId={runId} />;

  const beforeGoal =
    !task.goal_version &&
    task.waiting_reason !== "confirm_package" &&
    task.status !== "RESEARCHING";
  const title =
    task.status === "FAILED"
      ? "任务在创建运行前失败"
      : task.status === "CANCELLED"
        ? "任务已取消，未创建运行"
        : task.status === "EXECUTING"
          ? "正在同步运行编号…"
          : task.status === "RESEARCHING"
            ? "正在研究，尚未创建运行"
            : task.waiting_reason === "confirm_package"
              ? "等待确认实验资料包"
              : task.status === "CREATED" || task.waiting_reason === "confirm_goal"
                ? "请先确认研究目标"
                : "尚无执行记录";
  return (
    <div className="flex-1 overflow-auto">
      <div className="mx-auto max-w-2xl px-4 py-10">
        <EmptyState title={title}>
          <div className="flex flex-wrap items-center justify-center gap-3">
            <Link
              className="text-indigo-300 underline underline-offset-4"
              to={"/tasks/" + encodeURIComponent(task.id) + (beforeGoal ? "/chat" : "/research")}
            >
              {beforeGoal ? "返回对话" : "返回研究页"}
            </Link>
            <Button
              size="sm"
              onClick={() => void client.invalidateQueries({ queryKey: ["task", task.id] })}
            >
              刷新任务
            </Button>
          </div>
        </EmptyState>
      </div>
    </div>
  );
}

function Connection({ run }: { run: ExecutionRun }) {
  const { stream } = run;
  const { stopped, connection } = stream;
  const connected = !stopped && connection === "已连接";
  const label = stopped
    ? "运行已结束 · 历史日志"
    : run.terminal
      ? "运行结束 · 正在补齐日志"
      : "事件流：" + connection;
  return (
    <div className="flex items-center gap-2 text-xs text-ink-secondary">
      <span role="status" className="flex items-center gap-1.5">
        <span
          className={
            "size-1.5 rounded-full " +
            (connected ? "bg-emerald-400" : stopped ? "bg-ink-muted" : "bg-amber-400")
          }
        />
        {label}
      </span>
      {!stopped && !connected && connection !== "读取历史" && connection !== "连接中" && (
        <button className="text-indigo-300 hover:underline" onClick={stream.reconnect}>
          重新连接日志流
        </button>
      )}
    </div>
  );
}

function RunNotices({ run, taskId }: { run: ExecutionRun; taskId: string }) {
  const { stream, report } = run;
  return (
    <div className="max-h-[36%] shrink-0 space-y-1 overflow-auto text-xs empty:hidden">
      {stream.error && (
        <ErrorNotice message={stream.error.message} retry={() => void stream.retryHistory()} />
      )}
      {stream.connection === "事件解析失败" && !stream.stopped && (
        <ErrorNotice
          message="收到无法解析的事件，日志流已停止。请重连继续读取。"
          retry={stream.reconnect}
        />
      )}
      {run.mismatch && (
        <p className="p-3 text-amber-200">正在同步最新运行，暂不展示其他运行的进度。</p>
      )}
      {run.progressError && (
        <ErrorNotice message={run.progressError.message} retry={() => void run.retryProgress()} />
      )}
      {report.data && !run.showReview && (
        <div className="flex flex-wrap items-center gap-3 bg-sidebar px-4 py-2 text-ink-secondary">
          <span>{run.noPatch ? "本次运行未产出补丁" : "正在校验报告…"}</span>
          <ReportDownload taskId={taskId} report={report.data.report} />
        </div>
      )}
      {report.isError &&
        (run.unpublished ? (
          <div className="flex items-center gap-3 bg-sidebar px-4 py-2 text-ink-secondary">
            本次运行尚无已发布报告
            <button
              className="text-indigo-300 hover:underline"
              onClick={() => void report.refetch()}
            >
              重新查询
            </button>
          </div>
        ) : (
          <ErrorNotice message={report.error.message} retry={() => void report.refetch()} />
        ))}
    </div>
  );
}

function RunWorkspace({ task, runId }: { task: Task; runId: string }) {
  const run = useExecutionRun(task, runId);
  const { stream, report } = run;
  const container = useRef<HTMLDivElement>(null);
  const { runPanelOpen, setRunPanelOpen } = useWorkspace();
  const [width, setWidth] = useState(1120);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [pane, setPane] = useState<"log" | "changes">("log");
  useLayoutEffect(() => {
    const observer = new ResizeObserver(([entry]) => {
      setWidth(entry.contentRect.width);
      if (entry.contentRect.width >= 810) setMobileOpen(false);
    });
    observer.observe(container.current!);
    return () => observer.disconnect();
  }, []);
  const compact = width < 810;
  const details = compact ? mobileOpen : runPanelOpen;
  const split = width >= (details ? 1120 : 900);
  const showLog = !run.showReview || split || pane === "log";
  const showChanges = run.showReview && (split || pane === "changes");
  const fullDetails = compact && details;

  function close() {
    if (compact) setMobileOpen(false);
    else setRunPanelOpen(false);
    requestAnimationFrame(() =>
      document.getElementById(compact ? "open-run-details" : "run-panel-toggle")?.focus(),
    );
  }

  return (
    <div
      ref={container}
      className="flex min-h-0 min-w-0 flex-1 flex-col"
      onKeyDown={(e) => {
        if (e.key === "Escape" && details) close();
      }}
    >
      <ExecutionPipeline run={run} />
      <div className="flex min-h-0 flex-1">
        <div className={fullDetails ? "hidden" : "flex min-w-0 flex-1 flex-col"}>
          <div className="flex shrink-0 flex-wrap items-center justify-between gap-2 border-b border-border bg-sidebar px-3 py-2">
            <div className="flex items-center gap-2">
              {run.showReview && !split ? (
                <>
                  <Button
                    size="sm"
                    variant={showLog ? "secondary" : "ghost"}
                    aria-pressed={showLog}
                    onClick={() => setPane("log")}
                  >
                    <Terminal className="size-3.5" />
                    日志
                  </Button>
                  <Button
                    size="sm"
                    variant={showChanges ? "secondary" : "ghost"}
                    aria-pressed={showChanges}
                    onClick={() => setPane("changes")}
                  >
                    <FileDiff className="size-3.5" />
                    文件变更
                  </Button>
                </>
              ) : (
                <h2 className="flex items-center gap-2 text-xs font-medium">
                  <Terminal className="size-4 text-indigo-300" />
                  {run.showReview ? "日志与文件变更" : "执行日志"}
                </h2>
              )}
              {compact && (
                <Button
                  size="sm"
                  id="open-run-details"
                  onClick={() => {
                    setMobileOpen(true);
                    requestAnimationFrame(() =>
                      document.getElementById("close-run-details")?.focus(),
                    );
                  }}
                >
                  <PanelRight className="size-3.5" />
                  运行详情
                </Button>
              )}
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Connection run={run} />
              {report.data && isMock && (
                <Link
                  className="flex items-center gap-1 text-xs text-indigo-300 hover:underline"
                  to={"/tasks/" + encodeURIComponent(task.id) + "/report"}
                >
                  <FileText className="size-3.5" />
                  查看报告
                </Link>
              )}
              <button
                className="rounded p-1.5 text-ink-secondary hover:bg-hover hover:text-ink"
                onClick={run.refresh}
                aria-label="刷新运行状态"
                title="刷新运行状态"
              >
                <RefreshCw className="size-3.5" />
              </button>
            </div>
          </div>
          <RunNotices taskId={task.id} run={run} />
          <div className="flex min-h-0 flex-1">
            <div hidden={!showLog} className="min-w-0 flex-1">
              <ExecutionTerminal
                events={stream.events}
                loading={stream.loading}
                failed={!!stream.error}
                visible={showLog && !fullDetails}
              />
            </div>
            {run.showReview && report.data && (
              <section
                hidden={!showChanges}
                aria-label="文件变更"
                className="min-w-0 flex-1 border-l border-border"
              >
                <RunChanges
                  key={report.data.report.artifact_id}
                  taskId={task.id}
                  attempts={run.attempts}
                  report={report.data.report}
                />
              </section>
            )}
          </div>
        </div>
        {details && (
          <div
            className={
              compact ? "min-w-0 flex-1" : "w-[260px] shrink-0 @min-[1250px]/task:w-[300px]"
            }
          >
            <RunDetailsPanel task={task} run={run} close={close} />
          </div>
        )}
      </div>
    </div>
  );
}
