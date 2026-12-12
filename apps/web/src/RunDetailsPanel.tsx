import { Activity, Check, Cpu, FileDiff, PanelRightClose, Pause, Square, X } from "lucide-react";
import type { Schema } from "./api/contracts";
import { Button } from "./components";
import type { ExecutionRun } from "./useExecutionRun";

const stages = [
  ["environment_setup", "环境准备"],
  ["baseline_reproduction", "基线复现"],
  ["solution_execution", "方案执行"],
  ["independent_verification", "独立验证"],
] as const;

const runLabels: Record<Schema["RunStatus"], string> = {
  QUEUED: "排队中",
  PROVISIONING: "准备中",
  RUNNING: "运行中",
  FINISHED: "已结束",
  FAILED: "失败",
  CANCELLED: "已取消",
};

function currentStage(run: ExecutionRun) {
  const latest = run.stream.events.filter((e) => e.type === "execution.stage_changed").at(-1);
  return run.progress?.stage ?? latest?.payload.stage;
}

export function ExecutionPipeline({ run }: { run: ExecutionRun }) {
  const current = currentStage(run);
  const seen = new Set(
    run.stream.events
      .filter((e) => e.type === "execution.stage_changed")
      .map((e) => e.payload.stage),
  );
  return (
    <ol
      aria-label="执行阶段"
      className="flex shrink-0 items-center border-b border-border bg-sidebar px-2 py-3 text-xs @min-[650px]/task:px-[6%]"
    >
      {stages.map(([id, label], index) => {
        const active = id === current;
        const failed = active && run.progress?.status === "FAILED";
        const color = failed
          ? "bg-rose-500/15 text-rose-300"
          : active && !run.terminal
            ? "bg-accent text-white"
            : seen.has(id) || active
              ? "bg-indigo-400/15 text-indigo-200"
              : "bg-hover text-ink-secondary";
        return (
          <li
            key={id}
            aria-current={active ? "step" : undefined}
            className="flex min-w-0 flex-1 items-center @min-[560px]/task:first:flex-none"
          >
            {index > 0 && (
              <span className="mx-3 hidden h-px flex-1 bg-border-strong @min-[560px]/task:block" />
            )}
            <span
              className={
                "flex flex-1 flex-col items-center gap-1.5 @min-[560px]/task:flex-none @min-[560px]/task:flex-row " +
                (failed
                  ? "text-rose-300"
                  : active
                    ? "font-medium text-indigo-200"
                    : "text-ink-secondary")
              }
            >
              <span
                aria-hidden="true"
                className={"grid size-5 place-items-center rounded-full font-mono " + color}
              >
                {failed ? (
                  <X className="size-3.5" />
                ) : (!active && seen.has(id)) || (active && run.progress?.status === "FINISHED") ? (
                  <Check className="size-3.5" />
                ) : (
                  index + 1
                )}
              </span>
              {label}
              <span className="sr-only">
                {active ? "当前记录" : seen.has(id) ? "已进入" : "暂无记录"}
              </span>
            </span>
          </li>
        );
      })}
    </ol>
  );
}

type Props = {
  task: Schema["TaskDetail"];
  run: ExecutionRun;
  close: () => void;
};

export function RunDetailsPanel({ task, run, close }: Props) {
  const latest = run.stream.events.at(-1);
  const stage = currentStage(run);
  const facts = [
    ["运行编号", task.latest_run_id],
    [
      "实验资料包",
      task.package_version ? "v" + task.package_version.version + " · 已冻结" : "暂无版本",
    ],
    [
      "运行状态",
      run.progress
        ? runLabels[run.progress.status]
        : run.mismatch
          ? "正在核对运行编号"
          : "暂无进度记录",
    ],
    [
      run.terminal ? "最后阶段" : "当前阶段",
      stages.find(([id]) => id === stage)?.[1] ?? "尚无记录",
    ],
    [
      "最近事件",
      latest
        ? "#" + latest.seq + " · " + new Date(latest.timestamp).toLocaleTimeString()
        : "暂无记录",
    ],
  ];
  return (
    <aside
      aria-label="运行详情"
      className="flex h-full min-h-0 flex-col overflow-y-auto overscroll-contain border-l border-border bg-sidebar px-4 text-xs text-ink-secondary"
    >
      <div className="flex items-center gap-2 py-3">
        <Activity className="size-4 text-indigo-300" />
        <h2 className="text-sm font-medium text-ink">运行详情</h2>
        <button
          id="close-run-details"
          className="ml-auto rounded p-2 hover:bg-hover"
          aria-label="关闭运行详情"
          onClick={close}
        >
          <PanelRightClose className="size-4" />
        </button>
      </div>
      <dl className="grid grid-cols-[auto_minmax(0,1fr)] gap-x-4 gap-y-3 pb-5 tabular-nums">
        {facts.map(([key, value]) => (
          <div key={key} className="contents">
            <dt>{key}</dt>
            <dd className="break-all text-ink">{value}</dd>
          </div>
        ))}
      </dl>
      <section className="space-y-2 border-t border-border py-4 leading-5">
        <h3 className="flex items-center gap-2 font-medium text-ink">
          <Cpu className="size-4 text-indigo-300" />
          资源与租约
        </h3>
        <p>CPU、内存、Token、剩余时限、Worker 心跳和租约到期时间暂未接入。</p>
      </section>
      <section className="space-y-2 border-t border-border py-4 leading-5">
        <h3 className="flex items-center gap-2 font-medium text-ink">
          <FileDiff className="size-4 text-indigo-300" />
          文件变更
        </h3>
        <p>
          {run.noPatch
            ? "报告没有可预览的补丁，验证结论请查阅原始报告。"
            : run.attempts.isError
              ? "无法读取报告内容，请检查原始报告或重试。"
              : run.report.data
                ? "报告已发布，可按执行记录查看补丁。验证结论以报告为准。"
                : run.terminal
                  ? "尚无可读报告，请先检查本次运行的日志。"
                  : "报告发布后可查看补丁，运行期间不提供差异快照。"}
        </p>
      </section>
      {!run.terminal && (
        <div className="mt-auto space-y-3 border-t border-border py-4">
          <p>任务控制 · M2 接入</p>
          <div className="flex flex-wrap gap-2">
            <Button size="sm" disabled>
              <Pause className="size-3.5" />
              {task.status === "PAUSED" ? "恢复" : "暂停"}
            </Button>
            <Button size="sm" disabled>
              <Square className="size-3.5" />
              取消
            </Button>
          </div>
        </div>
      )}
    </aside>
  );
}
