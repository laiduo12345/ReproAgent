import type { Schema, TaskEvent, Verdict } from "./api/contracts";
import { verdictLabels, waitingReasonLabels } from "./components";

export const stages = [
  ["environment_setup", "准备原始环境"],
  ["baseline_reproduction", "复现原故障"],
  ["solution_execution", "执行修复方案"],
  ["independent_verification", "独立验证"],
] as const;

type Activity = Schema["ExecutionActivity"];
type Phase = NonNullable<Activity["stage"]>;
export type Tone = "running" | "done" | "warn" | "failed" | "idle" | "skipped" | "info";
export type Step = {
  id: string;
  title: string;
  activity: Activity;
  tone: Tone;
};
export type Group = {
  id: string;
  phase: Phase;
  start: number;
  end?: number;
  candidate?: Activity;
  title: string;
  summary: string;
  tone: Tone;
  steps: Step[];
};

const tones: Record<Activity["status"], Tone> = {
  started: "running", completed: "done", warning: "warn", failed: "failed",
  denied: "warn", skipped: "skipped", info: "info",
};
const titles = new Map<Phase, string>([...stages, ["report", "生成报告"]]);

function verdictTone(verdict: Verdict): Tone {
  if (verdict === "VERIFIED_CONDITIONAL") return "done";
  if (verdict === "REPRODUCED_UNRESOLVED" || verdict === "ENVIRONMENT_UNSUPPORTED") return "failed";
  return "warn";
}

function stop(group: Group, end: number, tone: Tone, message: string) {
  group.end = end;
  group.summary = message;
  group.tone = tone;
  for (const step of group.steps) {
    if (step.tone === "running") step.tone = "info";
  }
}

// Rebuild from the provider's sorted, deduplicated run events. History may arrive after SSE.
// Tool invocations can overlap. A stage visit and an attempt are distinct from a stage name.
export function projectExecution(events: TaskEvent[]) {
  const groups = new Map<string, Group>();
  const steps = new Map<string, Step>();
  let current: Group | undefined;
  const structured = events.some(e => e.type === "log" && e.payload.activity?.group_id);
  let published = false;
  let start: number | undefined;
  let last = 0;
  for (const event of events) {
    const time = Date.parse(event.timestamp);
    start ??= time;
    last = time;
    if (!structured && event.type === "execution.stage_changed") {
      // Legacy logs have no call identity or verdict. Keep the observed transitions only.
      if (current) current.end = time;
      const phase = event.payload.stage;
      current = { id: event.event_id, phase, start: time, title: titles.get(phase) ?? "执行阶段",
        summary: "已进入此阶段", tone: "info", steps: [] };
      groups.set(current.id, current);
      continue;
    }
    if (event.type === "report.ready") {
      published = true;
      if (current?.phase === "report") stop(current, time, "done", "报告已发布");
      continue;
    }
    if (event.type !== "log") continue;
    const { activity: a, message } = event.payload;
    if (!a?.group_id || !a.step_id) continue;
    const phase = a.stage ?? "environment_setup";
    let group = groups.get(a.group_id);
    if (!group) {
      if (current && current.end == null) {
        const prepared = current.phase === "environment_setup" && phase === "baseline_reproduction";
        stop(current, time, prepared ? "done" : "info", prepared ? "环境已准备" : "本阶段已结束");
      }
      group = {
        id: a.group_id, phase, start: time, title: titles.get(phase)!, summary: "",
        steps: [], tone: "running",
      };
      groups.set(group.id, group);
      current = group;
    }
    if (a.kind === "stage" || a.kind === "report") {
      group.phase = phase;
      group.summary = message;
      if (a.candidate_index) {
        group.candidate = a;
        group.title = "方案 " + a.candidate_index + (a.candidate_title ? " · " + a.candidate_title : "");
        group.summary = phase === "independent_verification" ? "独立验证中" : a.recheck ? "恢复修复快照" : "修复中";
      } else if (a.kind === "stage") {
        group.steps.push({ id: a.step_id, title: message.replace(/^正在/, ""), activity: a, tone: "info" });
      }
      continue;
    }
    if (a.kind === "verification.fix") continue; // Full detail stays in the log and published report.
    const prior = steps.get(a.step_id);
    const tone = tones[a.status];
    if (prior) {
      prior.activity = a;
      prior.tone = tone;
      if (a.status !== "started") prior.title = prior.title.replace(/^正在/, "").replace(/。$/, "");
    } else {
      const step: Step = { id: a.step_id, title: message, activity: a, tone };
      steps.set(step.id, step);
      group.steps.push(step);
    }
    if (a.kind === "attempt_result" || a.kind === "baseline_result") {
      const summary = a.verdict ? verdictLabels[a.verdict] :
        a.kind === "baseline_result" && a.status === "completed" ? "已冻结基线" : message;
      stop(group, time, a.verdict ? verdictTone(a.verdict) : tone, summary);
    } else if (a.kind === "retry") stop(group, time, "warn", message);
  }
  return { groups: [...groups.values()], published, start, last, structured };
}

export function executionView(
  projection: ReturnType<typeof projectExecution>, task: Schema["TaskDetail"],
  progress?: Schema["RunProgress"] | null, verdict?: Verdict,
) {
  const { groups, published, start, last, structured } = projection;
  const cancelled = task.status === "CANCELLED" || progress?.status === "CANCELLED";
  const failed = task.status === "FAILED" || progress?.status === "FAILED";
  const ended = cancelled || failed || published || progress?.status === "FINISHED" ||
    task.status === "COMPLETED" || task.status === "RESEARCHING";
  const waiting = !ended && (task.status === "PAUSED" || task.status === "WAITING_USER" || task.status === "CANCELLING");
  const active = groups.at(-1);
  const attempts = groups.filter(g => g.candidate);
  const plan = attempts.at(-1);
  const phase = structured ? active?.phase : progress?.stage ?? active?.phase;
  const current = phase === "report" ? groups.at(-2)?.phase : phase;
  const running = !ended && !waiting;
  const pending = active?.steps.filter(s => s.tone === "running") ?? [];
  const recent = pending.at(-1) ?? active?.steps.at(-1);
  const count = plan?.candidate;
  const detail = (phase === "solution_execution" || phase === "independent_verification") && count
    ? ["方案 " + count.candidate_index + "/" + count.candidate_count, count.candidate_title].filter(Boolean).join(" · ")
    : phase ? titles.get(phase)! : "";
  let focus = recent?.tone === "running" || (recent?.tone === "info" && recent.title.startsWith("正在"))
    ? recent.title : active?.summary || detail || "正在等待运行记录";
  let tone: Tone = "running";
  if (cancelled) { focus = "已取消执行"; tone = "skipped"; }
  else if (failed) { focus = "本次运行失败"; tone = "failed"; }
  else if (ended) {
    focus = verdict ? verdictLabels[verdict] : published ? "报告已发布" : "本次运行已结束";
    tone = verdict ? verdictTone(verdict) : "info";
  } else if (waiting) {
    focus = task.status === "CANCELLING" ? "正在停止运行" : task.status === "PAUSED" ? "已暂停执行"
      : task.waiting_reason ? waitingReasonLabels[task.waiting_reason] : "等待确认";
    tone = "warn";
  } else if (progress?.status === "QUEUED" && !active) focus = "正在排队，等待工作进程";
  if (!structured && running && phase) focus = titles.get(phase)!;
  const displayed = groups.map(g => {
    if (g.end != null || running) return g;
    if (!structured) return { ...g, end: last };
    return { ...g, tone, summary: focus, end: last,
      steps: g.steps.map(s => s.tone === "running" ? { ...s, tone: "info" as const } : s) };
  });
  // A resumed worker can repeat a candidate. Keep the attempts visible, count its latest outcome once.
  const byCandidate = new Map(attempts.map(g => [g.candidate!.candidate_id, g]));
  const accepted = [...byCandidate.values()].filter(g => g.tone === "done").length;
  const subtitle = !structured ? "历史记录仅包含阶段信息，操作详情见原始日志。"
    : ended && count ? "共 " + count.candidate_count + " 个方案 · 有条件通过 " + accepted + " 个"
    : pending.length > 1 && running ? detail + " · " + pending.length + " 项操作进行中" : detail;
  const pipeline = stages.map(([id]) => {
    const group = structured && (id === "solution_execution" || id === "independent_verification")
      ? displayed.filter(g => g.candidate).at(-1)
      : displayed.filter(g => g.phase === id).at(-1);
    let state: Tone = ended ? "skipped" : "idle";
    if (group?.phase === id) state = group.tone;
    if (id === "solution_execution" && group?.phase === "independent_verification") state = "done";
    if (id === "solution_execution" && group?.candidate?.recheck) state = "skipped";
    if (id === "independent_verification" && group?.end != null && group.phase === "solution_execution") state = "skipped";
    return { id, state, groupId: state === "skipped" ? undefined : group?.id };
  });
  return { groups: displayed, pipeline, start, last, current, active, plan, tone, focus, subtitle, ended, running, structured };
}
export type ExecutionView = ReturnType<typeof executionView>;
