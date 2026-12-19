import { registerSandbox, finishSandbox, snapshot } from "./sandboxes";
import { goalReference } from "../api/contracts";
import { sameVersion } from "../api/report";
import { defaultBudget, defaultResources } from "./model-settings";
import type { Grant } from "../OutboundConsent";
import type { Schema, TaskEvent, TaskStatus } from "../api/contracts";
import { demoFlowId, isDemoFlow, type DemoAction } from "../api/demo";
import { createdAt, prompt, sampleGoal, samplePlan, sampleVersion } from "./pandas";

import { attemptId, buildReport, defaultSelection } from "./report";

type EventInput = {
  [Kind in TaskEvent["type"]]: Omit<
    Extract<TaskEvent, { type: Kind }>,
    "event_id" | "seq" | "task_id" | "timestamp"
  >;
}[TaskEvent["type"]];

type MockTask = {
  decisions?: Schema["Approval"][];
  grant?: Grant;
  budget?: Schema["BudgetLimits"];
  initialResources?: Schema["ResourceLimits"];
  resources?: Schema["ResourceLimits"];
  detail: Schema["TaskDetail"];
  messages: Schema["TaskMessage"][];
  events: TaskEvent[];
  progress: Schema["RunProgress"] | null;
  sampleLogs: number;
  sourceRunId?: string;
  earlier?: MockTask[];
  cancelling?: Schema["CancelCommand"]["retention_policy"];
  resumeStage?: "RESEARCHING" | "EXECUTING";
  selected?: string[];
  draftHistory?: Schema["PlanDraft"][];
  goalHistory?: Schema["GoalCardVersion"][];
  outcome?: Schema["ResearchOutcome"];
  pendingFeedback?: Schema["ResearchFeedback"];
  publishedPlan?: Schema["PlanDraft"];
  updatedGoal?: Schema["GoalCardVersion"];
};

export function mockControls(task: MockTask): Schema["Controls"] {
  const { status } = task.detail;
  if (status === "CANCELLING") return { allowed_actions: [], pending_action: "cancel", retention_policy: task.cancelling };
  if (["CANCELLED", "FAILED", "COMPLETED"].includes(status)) return { allowed_actions: [] };
  if (status === "PAUSED") return { allowed_actions: ["resume", "cancel"], resume_stage: task.resumeStage ?? "EXECUTING" };
  return { allowed_actions: status === "RESEARCHING" || status === "EXECUTING" ? ["pause", "cancel"] : ["cancel"] };
}

export function controlMock(task: MockTask, action: Schema["Controls"]["allowed_actions"][number],
  policy: Schema["CancelCommand"]["retention_policy"] = "destroy_on_stop") {
  const { status } = task.detail;
  if (action === "pause") task.resumeStage = status === "RESEARCHING" ? "RESEARCHING" : "EXECUTING";
  if (action === "cancel") {
    if (task.progress) task.progress.status = "CANCELLED";
    const rows = snapshot().filter(s => s.task_id === task.detail.id && s.status !== "DESTROYED");
    for (const row of rows) {
      row.retention_policy = policy;
      row.requested_action = policy === "retain_until_ttl" ? "stop" : "release";
      row.action_requested_at = new Date().toISOString();
    }
    if (rows.length) task.cancelling = policy;
    transition(task, rows.length ? "CANCELLING" : "CANCELLED");
  } else {
    transition(task, action === "resume" ? task.resumeStage ?? "EXECUTING" : "PAUSED");
  }
  return { task_id: task.detail.id, status: task.detail.status, revision: task.detail.revision,
    waiting_reason: null, controls: mockControls(task) } satisfies Schema["ControlResult"];
}

function makeTask(detail: Schema["TaskDetail"]): MockTask {
  return { detail, messages: [], events: [], progress: null, sampleLogs: 0 };
}

function appendEvent(task: MockTask, input: EventInput) {
  const seq = (task.events.at(-1)?.seq ?? 0) + 1;
  const event: TaskEvent = {
    ...input,
    event_id: `${task.detail.id}-event-${seq}`,
    seq,
    task_id: task.detail.id,
    timestamp: new Date().toISOString(),
  };
  task.events.push(event);
  return event;
}

function newTask(id: string, title: string, date: string) {
  return makeTask({
    id, title, status: "CREATED", revision: 0, created_at: date, updated_at: date,
  });
}

function seedMessages(task: MockTask) {
  addMessage(task, "user", prompt);
  addMessage(task, "assistant", "请审阅目标中的 CSV 样本、运行环境和预期类型。");
}

const samples = [
  ["配置启动异常", "CREATED"],
  ["审阅 CSV 复现目标", "WAITING_USER", "confirm_goal"],
  ["NumPy 依赖冲突研究", "RESEARCHING"],
  ["pandas CSV Int64 类型转换异常", "EXECUTING"],
  ["编码异常调查", "PAUSED"],
  ["停止配置实验", "CANCELLING"],
  ["已取消的依赖实验", "CANCELLED"],
  ["CSV 修复验证", "COMPLETED"],
  ["环境准备失败", "FAILED"],
  ["等待审阅候选方案", "WAITING_USER", "confirm_package"],
  ["等待追加预算", "WAITING_USER", "budget_exhausted"],
  ["等待确认方案变更", "WAITING_USER", "plan_change"],
  ["等待确认恢复", "WAITING_USER", "recovery_uncertain"],
  ["等待补充 pandas 版本", "WAITING_USER", "research_followup"],
] as const satisfies readonly [string, TaskStatus, Schema["WaitingReason"]?][];

const tasks = new Map<string, MockTask>([
  [demoFlowId, newTask(demoFlowId, "pandas CSV Int64 任务流转演示", createdAt)],
]);
for (const [index, [title, status, waiting_reason]] of samples.entries()) {
  const id = index < 9 ? `demo-${index + 1}` : `waiting-${index - 9}`;
  const task = makeTask({
    id, title, status, waiting_reason, revision: 0, created_at: createdAt, updated_at: createdAt,
  });
  if (waiting_reason === "research_followup") {
    task.detail.research_status = "needs_input";
    task.outcome = { status: "needs_input", job_id: "job-followup", created_at: createdAt,
      questions: ["请补充 pandas 版本。"], sources: [], warnings: [], retry_reason: "additional_context" };
  }
  if (status === "RESEARCHING" || waiting_reason === "research_followup" || waiting_reason === "confirm_package" || status === "EXECUTING" || status === "COMPLETED") {
    task.detail.goal_version = sampleVersion(id, "goal");
  }
  if (status === "EXECUTING" || status === "COMPLETED") {
    task.detail.package_version = sampleVersion(id, "package");
  }
  tasks.set(id, task);
}
seedMessages(tasks.get(demoFlowId)!);

function executionSamples(task: MockTask) {
  const run = task.detail.latest_run_id!;
  const selected = task.selected ?? defaultSelection;
  const candidates = planFor(task)!.candidates;
  const samples: { stage: Schema["ExecutionStage"]; message: string; activity: Schema["ExecutionActivity"] }[] = [];
  function add(stage: Schema["ExecutionStage"], message: string, facts: Schema["ExecutionActivity"]) {
    samples.push({ stage, message, activity: {
      stage, group_id: facts.attempt_id ?? run + "-" + stage, step_id: run + "-step-" + samples.length, ...facts,
    } });
  }
  if (task.detail.status === "FAILED") {
    add("environment_setup", "未找到本地实验镜像，环境准备失败。", { kind: "sandbox", status: "failed" });
    return samples;
  }
  add("environment_setup", "准备 Python 3.11 / pandas 2.2.3（演示）", { kind: "stage", status: "started" });
  add("baseline_reproduction", "基线复现：read_csv 推断 id.dtype 为 float64", { kind: "baseline_result", status: "completed" });
  selected.forEach((candidate_id, index) => {
    const candidate = {
      candidate_id, candidate_title: candidates.find(c => c.candidate_id === candidate_id)?.title,
      attempt_id: attemptId(run, index), candidate_index: index + 1, candidate_count: selected.length,
    };
    add("solution_execution", "正在执行修复方案 · " + candidate.candidate_title, { ...candidate, kind: "stage", status: "started" });
    add("independent_verification", "正在核对 id.dtype 和缺失值位置", { ...candidate, kind: "stage", status: "started" });
    if (task.detail.id === "demo-4") {
      add("independent_verification", "正在独立验证整数精度和缺失值位置。", {
        ...candidate, kind: "assertions", status: "started",
      });
      return;
    }
    add("independent_verification", index ? "未取得此方案的断言结果。" : "已验证整数精度和缺失值位置。", {
      ...candidate, kind: "attempt_result", status: index ? "warning" : "completed",
      verdict: index ? "INCONCLUSIVE" : "VERIFIED_CONDITIONAL", ...(!index && { passed: 2, total: 2 }),
    });
  });
  return samples;
}

function appendSample(task: MockTask, sample: ReturnType<typeof executionSamples>[number]) {
  const run_id = task.detail.latest_run_id!;
  const { stage, message, activity } = sample;
  if (task.progress?.run_id !== run_id || task.progress.stage !== stage) {
    setStage(task, stage, task.detail.status === "FAILED" ? "FAILED" : "RUNNING");
  }
  appendEvent(task, { type: "log", run_id, payload: { message, channel: "system", activity } });
  task.sampleLogs++;
}

function seedExecution(id: string, status: "RUNNING" | "FINISHED" | "FAILED") {
  const task = tasks.get(id)!;
  task.detail.latest_run_id = id + "-run-1";
  task.detail.package_version = sampleVersion(id, "package");
  const samples = executionSamples(task);
  for (const sample of status === "RUNNING" ? samples.slice(0, 3) : samples) appendSample(task, sample);
  if (status === "FINISHED") setStage(task, "independent_verification", status);
}
seedExecution("demo-4", "RUNNING");
seedExecution("demo-8", "FINISHED");
tasks.get("demo-8")!.budget = { ...defaultBudget(), max_iterations: 12 };
seedExecution("demo-9", "FAILED");
registerSandbox(tasks.get("demo-4")!.detail);
registerSandbox(tasks.get("demo-8")!.detail, "STOPPED");
registerSandbox(tasks.get("demo-9")!.detail, "EXPIRED");

export function taskFor(id: string) {
  const task = tasks.get(id);
  if (task?.cancelling && !snapshot().some(row => row.task_id === id &&
      row.status !== "DESTROYED" && !(row.status === "STOPPED" && !row.requested_action))) {
    task.cancelling = undefined;
    transition(task, "CANCELLED");
  }
  return task;
}

export function listTasks(): Schema["TaskSummary"][] {
  return [...tasks.values()]
    .map(({ detail: { id, title, status, waiting_reason, updated_at } }) => ({
      id, title, status, waiting_reason, updated_at,
    }))
    .sort((a, b) => b.updated_at.localeCompare(a.updated_at));
}

export function dashboardSummary(): Schema["DashboardSummary"] {
  const all = [...tasks.values()];
  const running = all.filter(({ progress }) =>
    progress?.status === "RUNNING" || progress?.status === "PROVISIONING",
  ).length;
  return {
    waiting_confirmation: all.filter(({ detail }) =>
      detail.waiting_reason === "confirm_goal" || detail.waiting_reason === "confirm_package",
    ).length,
    executing: running,
    queued: all.filter(({ progress }) => progress?.status === "QUEUED").length,
    sandbox_usage: { used: snapshot().filter((row) => row.stopped_at === null).length, capacity: 4 },
  };
}

let taskCount = 0;
export function createTask(body: Schema["TaskCreateRequest"], grant: Grant) {
  const id = `demo-new-${++taskCount}`;
  const title = body.prompt?.trim().split(/\r?\n/, 1)[0] ?? "pandas CSV Int64 演示任务";
  const task = newTask(id, title, new Date().toISOString());
  task.grant = grant;
  task.budget = defaultBudget();
  task.initialResources = defaultResources();
  if (body.prompt) addMessage(task, "user", body.prompt);
  tasks.set(id, task);
  return task.detail;
}

export function cloneMock(current: MockTask, body: Schema["CloneCommand"], grant: Grant): Schema["CloneReceipt"] {
  const detail = createTask({}, grant);
  const clone = taskFor(detail.id)!;
  clone.detail.title = current.detail.title;
  const origin = { task_id: current.detail.id, source_run_id: body.source_run_id ?? null,
    goal_version: body.goal_version, package_version: body.package_version ?? null,
    copied_inputs: [], skipped_inputs: [] };
  clone.detail.origin = origin;
  addMessage(clone, "user", "克隆目标 · " + clone.detail.title);
  transition(clone, "WAITING_USER", "confirm_goal");
  return { task_id: detail.id, revision: clone.detail.revision, origin };
}

export function versionFor(current: MockTask, runId: string) {
  return current.detail.latest_run_id === runId ? current :
    current.earlier?.find(item => item.detail.latest_run_id === runId);
}

export function rerunMock(current: MockTask, runId: string): Schema["RunReceipt"] {
  const before = structuredClone({ ...current, earlier: undefined });
  (current.earlier ??= []).unshift(before);
  current.sourceRunId = runId;
  current.sampleLogs = 0;
  const run_id = current.detail.id + "-run-" + (1 + current.earlier.length);
  current.detail.latest_run_id = run_id;
  transition(current, "EXECUTING");
  registerSandbox(current.detail, "ACTIVE", current.budget?.sandbox_ttl_ms);
  appendSample(current, executionSamples(current)[0]);
  return { task_id: current.detail.id, revision: current.detail.revision, source_run_id: runId,
    run_id, package_version: current.detail.package_version! };
}

export function deleteTask(task: MockTask): "ok" | "confirmation_conflict" {
  if (task.detail.goal_version || (task.detail.status !== "CREATED" && task.detail.waiting_reason !== "confirm_goal")) {
    return "confirmation_conflict";
  }
  tasks.delete(task.detail.id);
  return "ok";
}

export function addMessage(
  task: MockTask,
  role: Schema["TaskMessage"]["role"],
  text: string,
  extra?: {
    attachments?: Schema["MessageAttachment"][];
    source?: Schema["ImportedSource"];
  },
) {
  const message: Schema["TaskMessage"] = {
    message_id: `${task.detail.id}-message-${task.messages.length + 1}`,
    role,
    text,
    attachments: extra?.attachments ?? [],
    source: extra?.source,
    created_at: new Date().toISOString(),
  };
  task.messages.push(message);
  appendEvent(task, { type: "message.added", payload: { message_id: message.message_id } });
  return message;
}

export function goalFor(task: MockTask) {
  const { id, status } = task.detail;
  if (status === "CREATED") return;
  const goal = task.updatedGoal ?? sampleGoal(id, task.messages[0]?.message_id);
  return task.budget ? { ...goal, budget: task.budget } : goal;
}

export function editMockGoal(task: MockTask, input: Schema["GoalUpdateRequest"]) {
  const previous = goalFor(task)!;
  const card = structuredClone(previous);
  const msg = addMessage(task, "user", "更新目标草稿");
  const fact = (value: string | null, old?: Schema["GoalFact"]): Schema["GoalFact"] =>
    old?.value === value ? old : { value, level: value === null ? "unknown" : "confirmed", source_refs: [msg.message_id] };
  for (const name of ["goal", "observed_behavior", "expected_behavior"] as const) {
    if (input[name] != null) card[name] = fact(input[name], card[name]);
  }
  if (input.environment) card.environment = input.environment.map(({ name, value }) =>
    ({ ...fact(value, previous.environment.find(e => e.name === name)), name }));
  for (const key of ["reproduction_steps", "constraints", "acceptance_criteria"] as const) {
    const old = [...previous[key]];
    if (input[key]) card[key] = input[key].map(value => {
      const index = old.findIndex(entry => entry.value === value);
      return fact(value, index < 0 ? undefined : old.splice(index, 1)[0]);
    });
  }
  if (input.acceptance_criteria) card.independent_acceptance = true;
  else if (input.expected_behavior && !previous.independent_acceptance) card.acceptance_criteria = [card.expected_behavior];
  if (input.research_mode) {
    card.research_mode = input.research_mode;
    card.specified_solution = input.specified_solution ?? null;
  }
  if (input.budget) {
    card.budget = input.budget;
    task.budget = input.budget;
  }
  card.created_at = msg.created_at;
  card.version++;
  card.content_hash = card.version.toString(16).padStart(64, "0");
  task.updatedGoal = card;
  transition(task, "WAITING_USER", "confirm_goal");
  appendEvent(task, { type: "goal.updated", payload: { version: goalReference(card) } });
  return card;
}

export function planFor(task: MockTask) {
  const { id, waiting_reason, latest_run_id } = task.detail;
  if (waiting_reason !== "confirm_package" && !latest_run_id) return;
  if (task.publishedPlan) return task.publishedPlan;
  const plan = samplePlan(id);
  Object.assign(plan.environment_spec, task.resources ?? task.initialResources ?? {disk_bytes: 20 * 2 ** 30});
  if (task.detail.goal_version) plan.goal_version = task.detail.goal_version;
  if (task.draftHistory?.length) {
    plan.reference.version += task.draftHistory.length;
    plan.reference.content_hash = plan.reference.version.toString(16).padStart(64, "0");
  }
  return task.budget ? { ...plan, budget: task.budget } : plan;
}

export function mockResources(task: MockTask, update?: Schema["ResourceUpdate"]) {
  const plan = planFor(task);
  if (!plan) {
    if (update) return;
    const initial = task.initialResources ??= defaultResources();
    return { revision: task.detail.revision, initial, effective: initial, reviewed: null, disk_used_bytes: 0 };
  }
  const initial = task.initialResources ??= {
    cpu_millicores: plan.environment_spec.cpu_millicores, memory_bytes: plan.environment_spec.memory_bytes,
    disk_bytes: plan.environment_spec.disk_bytes ?? 20 * 2 ** 30,
  };
  if (update) {
    if (task.detail.waiting_reason !== "confirm_package" || update.expected_revision !== task.detail.revision ||
        !sameVersion(update.reviewed, plan.reference) || plan.verification_oracle.recheck?.length) return;
    (task.draftHistory ??= []).unshift(plan);
    task.resources = update.resources;
    const version = plan.reference.version + 1;
    task.publishedPlan = {...plan, environment_spec:{...plan.environment_spec,...update.resources},
      reference:{...plan.reference, version, content_hash:version.toString(16).padStart(64,"0")}};
    transition(task,"WAITING_USER","confirm_package");
    appendEvent(task,{type:"plan.updated",payload:{version:task.publishedPlan.reference}});
  }
  return {revision:task.detail.revision, initial, effective:task.resources ?? initial,
    reviewed:planFor(task)!.reference,disk_used_bytes:0};
}

function reviseMockGoal(task: MockTask) {
  const goal = goalFor(task)!;
  if (task.detail.goal_version) (task.goalHistory ??= []).unshift(goal);
  const version = goal.version + 1;
  task.updatedGoal = { ...goal, version, content_hash: version.toString(16).padStart(64, "0") };
  transition(task, "WAITING_USER", "confirm_goal");
  appendEvent(task, { type: "goal.updated", payload: { version: goalReference(task.updatedGoal) } });
}

export function reviewMock(task: MockTask, command: Schema["ResearchFeedback"]): Schema["ResearchReceipt"] | undefined {
  const { id, goal_version, revision, waiting_reason } = task.detail;
  const plan = planFor(task);
  if (command.expected_revision !== revision || !sameVersion(command.goal_version, goal_version)) return;
  if (plan && waiting_reason === "confirm_package") {
    if (!sameVersion(command.draft_version, plan.reference) ||
        command.keep_candidate_ids.some(id => !plan.candidates.some(c => c.candidate_id === id))) return;
    (task.draftHistory ??= []).unshift(plan);
    task.publishedPlan = undefined;
  } else if (waiting_reason !== "research_followup" || command.research_job_id !== task.outcome?.job_id ||
             command.keep_candidate_ids.length) return;
  addMessage(task, "user", command.feedback);
  if (command.action === "revise_goal") {
    reviseMockGoal(task);
  } else {
    task.pendingFeedback = command;
    if (task.budget?.max_search_rounds === 0) transition(task, "WAITING_USER", "budget_exhausted");
    else transition(task, "RESEARCHING");
  }
  return { task_id: id, revision: task.detail.revision, status: task.detail.status,
    waiting_reason: task.detail.waiting_reason ?? null,
    job_id: task.detail.status === "RESEARCHING" ? id + "-job-" + task.detail.revision : null };
}

export function versionsMock(task: MockTask) {
  const goal = goalFor(task);
  const plan = planFor(task);
  const { revision, waiting_reason, package_version: ref, latest_run_id: run } = task.detail;
  const drafts = (task.draftHistory ?? []).map(draft => ({ draft, confirmable: false }));
  if (plan) drafts.unshift({ draft: plan, confirmable: waiting_reason === "confirm_package" });
  const packages = ref && plan ? [{ package: { ...plan, ...ref, package_id: ref.object_id,
    task_id: task.detail.id, created_at: task.detail.updated_at, schema_version: 1,
    selected_candidate_ids: task.selected ?? plan.candidates.map(c => c.candidate_id),
    verification_oracle: { ...plan.verification_oracle, oracle_id: "sample", bundle_hash: ref.content_hash, schema_version: 1 },
  }, run_ids: run ? [run, ...(task.earlier ?? []).map(item => item.detail.latest_run_id!)] : [] }] : [];
  const goals = goal && sameVersion(goalReference(goal), task.detail.goal_version) ? [goal] : [];
  return { revision, goals: [...goals, ...task.goalHistory ?? []], drafts, packages };
}

export function reportFor(task: MockTask) {
  const { latest_run_id, status } = task.detail;
  if (latest_run_id && status === "COMPLETED") {
    return buildReport(task.detail.id, latest_run_id, task.selected, true, task.detail.package_version!);
  }
}

export async function runFor(task: MockTask): Promise<Schema["RunDetail"] | null> {
  const { id, latest_run_id, goal_version, package_version, created_at, updated_at } = task.detail;
  if (!latest_run_id) return null;
  const bundle = await reportFor(task);
  const plan = planFor(task);
  const report = bundle?.response;
  const archived = (file: Schema["ArtifactRef"]) => ({ ...file, available: true, unavailable_reason: null });
  const selected = task.selected ?? bundle?.attempts.map((attempt) => attempt.candidate_id) ?? [];
  return {
    task_id: id, run_id: latest_run_id, created_at, updated_at, kind: task.sourceRunId ? "rerun" : "execute",
    source_run_id: task.sourceRunId, confirmation_id: null,
    status: task.progress?.status ?? (report ? "FINISHED" : "QUEUED"),
    goal_version: goal_version ?? null, package_version: package_version ?? null,
    selected_candidate_ids: selected, verification: report?.verification ?? null,
    candidates: plan?.candidates.filter((item) => selected.includes(item.candidate_id)) ?? [],
    source_evidence: plan?.source_evidence ?? [], verdict: report?.verification.verdict ?? null,
    report: report ? archived(report.report) : null,
    reproduction_package: report?.reproduction_package ? archived(report.reproduction_package) : null,
    attempts: bundle?.attempts.map((attempt, index) => ({
      attempt: { ...attempt, status: "FINISHED", sandbox_id: "demo-" + index },
      verification: bundle.verifications[index],
    })) ?? [],
    artifacts: (report?.artifacts ?? []).map(archived),
  };
}

function transition(task: MockTask, status: TaskStatus, waiting_reason?: Schema["WaitingReason"]) {
  const revision = task.detail.revision + 1;
  task.detail = {
    ...task.detail, status, waiting_reason, revision, updated_at: new Date().toISOString(),
  };
  appendEvent(task, { type: "task.status_changed", run_id: task.detail.latest_run_id, payload: { status, waiting_reason, revision } });
}

export function approvalFor(task: MockTask): Schema["Approval"] | null {
  const { id, revision, waiting_reason: source, updated_at } = task.detail;
  if (source !== "budget_exhausted" && source !== "plan_change" && source !== "recovery_uncertain") return null;
  return { task_id: id, request_id: source + "-" + revision, source, revision,
    reason: "演示请求，请核对当前任务。", created_at: Date.parse(updated_at), status: "pending", artifacts: [],
    current_budget: task.budget ?? defaultBudget(), allowed_actions: source === "budget_exhausted" ? ["extend", "deny"]
      : source === "recovery_uncertain" ? ["retry", "abandon"] : ["request_revision", "deny"] };
}

export function recordDecision(task: MockTask, item: Schema["Approval"], cmd: Schema["DecisionInput"]) {
  const record: Schema["Approval"] = { ...item, status: "resolved", allowed_actions: [], decision: cmd.action,
    decision_reason: cmd.reason, decided_at: Date.now(), approved_limits: cmd.limits };
  (task.decisions ??= []).unshift(record);
  if (cmd.limits) task.budget = cmd.limits;
  if (cmd.action === "request_revision") {
    reviseMockGoal(task);
  } else {
    transition(task, cmd.action === "extend" || cmd.action === "retry" ? "RESEARCHING" : "FAILED");
  }
  return record;
}

function setStage(task: MockTask, stage: Schema["ExecutionStage"], status: Schema["RunStatus"]) {
  const run_id = task.detail.latest_run_id!;
  task.progress = { run_id, stage, status };
  return appendEvent(task, { type: "execution.stage_changed", run_id, payload: { stage, status } });
}

export async function advanceDemo(task: MockTask, action: DemoAction) {
  const { id, status } = task.detail;
  if (!isDemoFlow(id)) return;
  switch (action) {
    case "prepare_goal":
      if (status !== "CREATED") return;
      if (!task.messages.length) seedMessages(task);
      transition(task, "WAITING_USER", "confirm_goal");
      appendEvent(task, { type: "goal.updated", payload: { version: sampleVersion(id, "goal") } });
      break;
    case "prepare_plan": {
      if (status !== "RESEARCHING") return;
      const job_id = id + "-job-" + task.detail.revision;
      const command = task.pendingFeedback;
      const previous = task.draftHistory?.[0];
      const progress = (kind: Schema["ResearchProgressPayload"]["kind"], summary: string) =>
        appendEvent(task, { type: "research.progress", payload: { job_id, stage: "research", kind, summary,
          ...(kind === "tool" && { tool: "search_public", outcome: "completed" }),
        } });
      if (command) progress("round", "补充检索第 1 轮");
      progress("tool", "研究工具调用已记录。");
      if (command) {
        progress("round", "补充检索第 2 轮");
        progress("tool", "研究工具调用已记录。");
      }
      progress("source", "已记录一条公开来源。");
      transition(task, "WAITING_USER", "confirm_package");
      const draft = planFor(task)!;
      if (previous && command?.draft_version) {
        const kept = previous.candidates.filter(c => command.keep_candidate_ids.includes(c.candidate_id));
        const extra = { candidate_id: "array-int64", title: "用 pandas.array 构造可空整数列（演示）",
          evidence_ids: ["nullable-int64"], steps: ['df["id"] = pd.array(df["id"], dtype="Int64")'],
          prerequisites: ["pandas 1.5，原始整数未丢失精度。"] };
        const existing = previous.candidates.some(c => c.candidate_id === extra.candidate_id);
        if (!kept.some(c => c.candidate_id === extra.candidate_id)) kept.push(extra);
        draft.candidates = kept;
        const retained = kept.length - Number(!existing);
        progress("feedback_summary", `补研方案：新增 ${Number(!existing)}，保留 ${retained}，排除 ${previous.candidates.length - retained}`);
      }
      task.pendingFeedback = undefined;
      task.publishedPlan = draft;
      task.detail.research_status = "reviewable";
      task.outcome = { status: "reviewable", job_id, sources: draft.source_evidence,
        created_at: task.detail.updated_at, questions: [], warnings: [] };
      appendEvent(task, { type: "plan.updated", payload: { version: draft.reference } });
      break;
    }
    case "pause":
      if (status !== "EXECUTING") return;
      transition(task, "PAUSED");
      break;
    case "resume":
      if (status !== "PAUSED") return;
      transition(task, "EXECUTING");
      break;
    case "complete":
      if (status !== "EXECUTING") return;
      await finishRun(task);
      break;
  }
  return task.detail;
}

export function confirm(
  task: MockTask,
  kind: "goal" | "plan",
  body: Schema["ConfirmationRequest"] | Schema["PlanConfirmationRequest"],
): Schema["ConfirmationResponse"] | "stale_confirmation" | "confirmation_conflict" {
  const id = task.detail.id;
  const ref = kind === "plan" ? (planFor(task)?.reference ?? sampleVersion(id, kind)) :
    task.updatedGoal ? { object_id: task.updatedGoal.goal_id, version: task.updatedGoal.version, content_hash: task.updatedGoal.content_hash }
      : sampleVersion(id, kind);
  const { reviewed, expected_revision } = body;
  if (expected_revision !== task.detail.revision || reviewed.object_id !== ref.object_id ||
      reviewed.version !== ref.version || reviewed.content_hash !== ref.content_hash) {
    return "stale_confirmation";
  }
  if (task.detail.waiting_reason !== (kind === "goal" ? "confirm_goal" : "confirm_package")) {
    return "confirmation_conflict";
  }

  let target = ref;
  if (kind === "goal") {
    task.detail.goal_version = ref;
    transition(task, "RESEARCHING");
  } else {
    const candidates = planFor(task)!.candidates;
    if (!("selected_candidate_ids" in body) ||
        new Set(body.selected_candidate_ids).size !== body.selected_candidate_ids.length ||
        body.selected_candidate_ids.some((id) => !candidates.some((candidate) => candidate.candidate_id === id))) {
      return "confirmation_conflict";
    }
    target = { ...sampleVersion(id, "package"), version: ref.version };
    task.detail.package_version = target;
    task.selected = body.selected_candidate_ids;
    task.detail.latest_run_id = `${id}-run-1`;
    transition(task, "EXECUTING");
    registerSandbox(task.detail, "ACTIVE", task.budget?.sandbox_ttl_ms);
    appendSample(task, executionSamples(task)[0]);
  }
  return {
    task: task.detail,
    confirmation: {
      confirmation_id: `${id}-confirmation-${kind}`,
      task_id: id,
      target_kind: kind === "goal" ? "goal" : "package",
      target,
      channel: "button",
      confirmed_at: task.detail.updated_at,
    },
  };
}

async function finishRun(task: MockTask) {
  const run_id = task.detail.latest_run_id!;
  const { response } = await buildReport(task.detail.id, run_id, task.selected, true, task.detail.package_version!);
  if (task.detail.status !== "EXECUTING") return;
  finishSandbox(task.detail.id);
  for (const sample of executionSamples(task).slice(task.sampleLogs)) appendSample(task, sample);
  setStage(task, "independent_verification", "FINISHED");
  appendEvent(task, { type: "report.ready", run_id, payload: { report: response.report } });
  transition(task, "COMPLETED");
}

export async function nextLiveEvent(task: MockTask, after: number) {
  const published = task.events.find((event) => event.seq > after);
  if (published) return published;
  const progress = task.progress;
  if (task.detail.status !== "EXECUTING" || progress?.status !== "RUNNING") return;
  if (after > (task.events.at(-1)?.seq ?? 0)) return;
  // The permanent running fixture pauses after the first demonstration attempt.
  if (task.detail.id === "demo-4" && task.sampleLogs >= 5) return;
  const sample = executionSamples(task)[task.sampleLogs];
  if (sample) appendSample(task, sample);
  else await finishRun(task);
  return task.events.find(event => event.seq > after);
}
