import { Activity, FileDiff, Layers, PanelRightClose } from "lucide-react";
import type { Schema } from "./api/contracts";
import { TaskControls } from "./TaskControls";
import type { ExecutionRun } from "./useExecutionRun";

import { stages } from "./execution-timeline";
import { Elapsed, StatusMark } from "./ExecutionTimeline";
import { verdictLabels } from "./components";

const runLabels: Record<Schema["RunStatus"], string> = {
  QUEUED: "排队中",
  PROVISIONING: "准备中",
  RUNNING: "运行中",
  FINISHED: "已结束",
  FAILED: "失败",
  CANCELLED: "运行已撤销",
};

function currentStage(run: ExecutionRun) {
  const latest = run.stream.events.filter((e) => e.type === "execution.stage_changed").at(-1);
  return run.timeline.groups.length ? run.timeline.current : run.progress?.stage ?? latest?.payload.stage;
}

export function ExecutionPipeline({ run, jump }: { run: ExecutionRun; jump: (id: string) => void }) {
  const current = currentStage(run);
  const { timeline: view } = run;
  return (
    <ol aria-label="执行阶段" className="flex shrink-0 items-center border-b border-border bg-sidebar px-2 py-3 text-xs @min-[650px]/task:px-[5%]">
      {stages.map(([id, label], index) => {
        const { state, groupId } = view.pipeline[index];
        const active = id === current && !view.ended && state !== "skipped" && view.active?.phase !== "report";
        const tone = !view.structured && active ? view.tone : state;
        const plan = view.plan?.candidate;
        return (
          <li key={id} aria-current={active ? "step" : undefined}
            className="flex min-w-0 flex-1 items-center @min-[560px]/task:first:flex-none">
            {index > 0 && <span className={"mx-3 hidden h-0.5 flex-1 rounded @min-[560px]/task:block " +
              (view.pipeline[index - 1].state === "done" && tone !== "idle" ? "bg-emerald-400/35" : "bg-border-strong")} />}
            <button type="button" disabled={!groupId} onClick={() => groupId && jump(groupId)}
              className={"flex flex-1 flex-col items-center gap-1.5 rounded px-1 py-0.5 enabled:hover:bg-hover @min-[560px]/task:flex-none @min-[560px]/task:flex-row " +
                (active ? "font-medium text-ink" : "text-ink-secondary")}>
              <StatusMark tone={tone} index={index} />
              <span>{label}</span>
              {active && index >= 2 && plan && (plan.candidate_count ?? 0) > 1 &&
                <span className="hidden rounded bg-indigo-400/10 px-1 font-mono text-indigo-200 @min-[650px]/task:inline">
                  {plan.candidate_index}/{plan.candidate_count}
                </span>}
            </button>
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
  jump: (id: string) => void;
};

export function RunDetailsPanel({ task, run, close, jump }: Props) {
  const latest = run.stream.events.at(-1);
  const stage = currentStage(run);
  const plans = run.timeline.groups.filter(g => g.candidate);
  const changes = [...(run.evidence.data?.changes.values() ?? [])].flat();
  const facts = [
    [
      "实验资料包",
      task.package_version ? "v" + task.package_version.version + " · 已冻结" : "暂无版本",
    ],
    [
      "运行状态",
      task.status === "PAUSED" ? "已暂停" :
      task.status === "WAITING_USER" && !run.timeline.ended ? "等待确认" :
      task.status === "CANCELLING" ? "已撤销排队，等待停止" :
      run.progress
        ? runLabels[run.progress.status]
        : run.mismatch
          ? "正在核对运行记录"
          : "暂无进度记录",
    ],
    [
      run.timeline.ended ? "最后阶段" : "当前阶段",
      run.timeline.active?.phase === "report" && !run.timeline.ended ? "生成报告" :
        stages.find(([id]) => id === stage)?.[1] ?? "尚无记录",
    ],
    ["最近更新", latest ? new Date(latest.timestamp).toLocaleTimeString() : "暂无记录"],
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
        {run.timeline.start != null && <>
          <dt>已记录时长</dt><dd><Elapsed start={run.timeline.start} end={run.timeline.running ? undefined : run.timeline.last} /></dd>
        </>}
      </dl>
      {!!plans.length && <section className="space-y-2 border-t border-border py-4">
        <h3 className="flex items-center gap-2 font-medium text-ink"><Layers className="size-4 text-indigo-300" />修复方案</h3>
        {plans.map(group => <button key={group.id} type="button" onClick={() => jump(group.id)}
          title={group.title} className="flex w-full items-center justify-between gap-2 rounded py-1.5 text-left hover:bg-hover">
          <span className="shrink-0">方案 {group.candidate?.candidate_index}</span>
          <span className="flex items-center gap-1.5"><StatusMark small tone={group.tone} />{group.summary}</span>
        </button>)}
      </section>}
      <section className="space-y-2 border-t border-border py-4 leading-5">
        <h3 className="flex items-center gap-2 font-medium text-ink">
          <FileDiff className="size-4 text-indigo-300" />
          变更记录
        </h3>
        <p className="[overflow-wrap:anywhere]">
          {changes.length ? changes.slice(0, 6).join(" · ") : run.noPatch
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
      {run.report.data?.verification && <section className="space-y-1 border-t border-border py-4">
        <h3 className="text-ink">报告结论</h3>
        <p>{verdictLabels[run.report.data.verification.verdict]}</p>
      </section>}
      <div className="mt-auto border-t border-border py-4 empty:hidden">
        <TaskControls task={task} inline />
      </div>
    </aside>
  );
}
