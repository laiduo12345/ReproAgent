import type { Schema, TaskEvent, TaskStatus } from "../api/contracts";
import { demoFlowId, isDemoFlow, type DemoAction } from "../api/demo";
import {
  createdAt,
  prompt,
  sampleGoal,
  samplePlan,
  sampleReport,
  sampleVersion,
} from "./pandas";
import type { GoalEdit, Telemetry } from "../api/preview";
let ready = false;

type EventInput = {
  [Kind in TaskEvent["type"]]: Omit<
    Extract<TaskEvent, { type: Kind }>,
    "event_id" | "seq" | "task_id" | "timestamp"
  >;
}[TaskEvent["type"]];

type MockTask = {
  detail: Schema["TaskDetail"];
  messages: Schema["TaskMessage"][];
  events: TaskEvent[];
  progress: Schema["RunProgress"] | null;
  sampleLogs: number;
  goal?: Schema["GoalCardVersion"];
  confirmations?: Schema["Confirmation"][];
};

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
  persistMocks();
  return event;
}

function newTask(id: string, title: string, date: string) {
  return makeTask({
    id,
    title,
    status: "CREATED",
    revision: 0,
    created_at: date,
    updated_at: date,
  });
}

function seedMessages(task: MockTask) {
  addMessage(task, "user", prompt);
  addMessage(
    task,
    "assistant",
    "请审阅目标中的 CSV 样本、运行环境和预期类型。",
  );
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
] as const satisfies readonly [string, TaskStatus, Schema["WaitingReason"]?][];

const tasks = new Map<string, MockTask>([
  [demoFlowId, newTask(demoFlowId, "pandas CSV Int64 任务流转演示", createdAt)],
]);
for (const [index, [title, status, waiting_reason]] of samples.entries()) {
  const id = index < 9 ? `demo-${index + 1}` : `waiting-${index - 9}`;
  const task = makeTask({
    id,
    title,
    status,
    waiting_reason,
    revision: 0,
    created_at: createdAt,
    updated_at: createdAt,
  });
  tasks.set(id, task);
}
seedMessages(tasks.get(demoFlowId)!);

const liveSample = tasks.get("demo-4")!;
liveSample.detail.latest_run_id = "demo-4-run-1";
liveSample.progress = {
  run_id: "demo-4-run-1",
  status: "RUNNING",
  stage: "solution_execution",
};
for (const message of [
  "准备隔离环境（示例）",
  "Python 3.11 / pandas 2.2.3",
  "基线：read_csv 推断 id.dtype 为 float64",
  "已记录基线（示例）",
  "方案：读取时指定 nullable Int64",
  "独立验证等待启动",
]) {
  appendEvent(liveSample, {
    type: "log",
    run_id: liveSample.progress.run_id,
    payload: { message },
  });
}
const completed = tasks.get("demo-8")!;
completed.detail.latest_run_id = "demo-8-run-1";
completed.progress = {
  run_id: "demo-8-run-1",
  status: "FINISHED",
  stage: "independent_verification",
};

const storageKey = "reproagent:m1-mock:v1";
if (typeof localStorage !== "undefined") {
  const saved = localStorage.getItem(storageKey);
  if (saved) {
    const parsed = JSON.parse(saved);
    if (parsed.version !== 1 || !Array.isArray(parsed.tasks))
      throw new Error(
        "Mock 存档无效，请清除 reproagent:m1-mock:v1 后重启演示。",
      );
    tasks.clear();
    for (const task of parsed.tasks as MockTask[])
      tasks.set(task.detail.id, task);
  }
}
ready = true;
export function persistMocks() {
  if (ready && typeof localStorage !== "undefined")
    localStorage.setItem(
      storageKey,
      JSON.stringify({ version: 1, tasks: [...tasks.values()] }),
    );
}

export function taskFor(id: string) {
  return tasks.get(id);
}

export function listTasks(): Schema["TaskSummary"][] {
  return [...tasks.values()]
    .map(({ detail: { id, title, status, waiting_reason, updated_at } }) => ({
      id,
      title,
      status,
      waiting_reason,
      updated_at,
    }))
    .sort((a, b) => b.updated_at.localeCompare(a.updated_at));
}

export function dashboardSummary(): Schema["DashboardSummary"] {
  const all = [...tasks.values()];
  const running = all.filter(
    ({ progress }) =>
      progress?.status === "RUNNING" || progress?.status === "PROVISIONING",
  ).length;
  return {
    waiting_confirmation: all.filter(
      ({ detail }) =>
        detail.waiting_reason === "confirm_goal" ||
        detail.waiting_reason === "confirm_package",
    ).length,
    executing: running,
    queued: all.filter(({ progress }) => progress?.status === "QUEUED").length,
    sandbox_usage: { used: running, capacity: 4 },
  };
}

export function createTask(body: Schema["TaskCreateRequest"]) {
  const id = `demo-new-${crypto.randomUUID()}`;
  const title =
    body.prompt?.trim().split(/\r?\n/, 1)[0] ?? "pandas CSV Int64 演示任务";
  const task = newTask(id, title, new Date().toISOString());
  if (body.prompt) addMessage(task, "user", body.prompt);
  tasks.set(id, task);
  persistMocks();
  return task.detail;
}

export function addMessage(
  task: MockTask,
  role: Schema["TaskMessage"]["role"],
  text: string,
  messageId?: string,
) {
  const message: Schema["TaskMessage"] = {
    message_id:
      messageId ?? `${task.detail.id}-message-${task.messages.length + 1}`,
    role,
    text,
    attachments: [],
    created_at: new Date().toISOString(),
  };
  task.messages.push(message);
  appendEvent(task, {
    type: "message.added",
    payload: { message_id: message.message_id },
  });
  return message;
}

export function goalFor(task: MockTask) {
  const { id, status } = task.detail;
  if (status !== "CREATED")
    return (task.goal ??= sampleGoal(id, task.messages[0]?.message_id));
}

export function planFor(task: MockTask) {
  const { id, waiting_reason, latest_run_id } = task.detail;
  if (waiting_reason === "confirm_package" || latest_run_id) {
    const plan = samplePlan(id),
      goal = goalFor(task);
    if (goal) {
      plan.goal_version = {
        object_id: goal.goal_id,
        version: goal.version,
        content_hash: goal.content_hash,
      };
      plan.budget = goal.budget;
      if (goal.research_mode === "specified")
        plan.candidates = [
          {
            candidate_id: "specified",
            title: "指定方案验证",
            steps: [goal.specified_solution!],
            derivation: "用户指定的核心方法；未经重新确认不得改变。",
            evidence_ids: [],
            prerequisites: ["遵守已确认目标的范围。"],
          },
        ];
    }
    return plan;
  }
}

export function reportFor(task: MockTask) {
  const { latest_run_id, status } = task.detail;
  if (latest_run_id && status === "COMPLETED")
    return sampleReport(latest_run_id);
}

function transition(
  task: MockTask,
  status: TaskStatus,
  waiting_reason?: Schema["WaitingReason"],
) {
  const revision = task.detail.revision + 1;
  task.detail = {
    ...task.detail,
    status,
    waiting_reason,
    revision,
    updated_at: new Date().toISOString(),
  };
  appendEvent(task, {
    type: "task.status_changed",
    payload: { status, waiting_reason, revision },
  });
}

function setStage(
  task: MockTask,
  stage: Schema["ExecutionStage"],
  status: Schema["RunStatus"],
) {
  const run_id = task.detail.latest_run_id!;
  task.progress = { run_id, stage, status };
  return appendEvent(task, {
    type: "execution.stage_changed",
    run_id,
    payload: { stage, status },
  });
}

export function advanceDemo(task: MockTask, action: DemoAction) {
  const { id, status } = task.detail;
  if (!isDemoFlow(id)) return;
  switch (action) {
    case "prepare_goal":
      if (status !== "CREATED") return;
      if (!task.messages.length) seedMessages(task);
      transition(task, "WAITING_USER", "confirm_goal");
      appendEvent(task, {
        type: "goal.updated",
        payload: { version: sampleVersion(id, "goal") },
      });
      break;
    case "prepare_plan":
      if (status !== "RESEARCHING") return;
      transition(task, "WAITING_USER", "confirm_package");
      appendEvent(task, {
        type: "plan.updated",
        payload: { version: sampleVersion(id, "plan") },
      });
      break;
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
      transition(task, "COMPLETED");
      setStage(task, "independent_verification", "FINISHED");
      appendEvent(task, {
        type: "report.ready",
        run_id: task.detail.latest_run_id!,
        payload: { report: reportFor(task)!.report },
      });
      break;
  }
  return task.detail;
}

export function confirm(
  task: MockTask,
  kind: "goal" | "plan",
  body: Schema["ConfirmationRequest"] | Schema["PlanConfirmationRequest"],
  channel: "button" | "conversation" = "button",
):
  | Schema["ConfirmationResponse"]
  | "stale_confirmation"
  | "confirmation_conflict" {
  const id = task.detail.id;
  const goal = goalFor(task);
  const ref =
    kind === "goal" && goal
      ? {
          object_id: goal.goal_id,
          version: goal.version,
          content_hash: goal.content_hash,
        }
      : sampleVersion(id, kind);
  const { reviewed, expected_revision } = body;
  if (
    expected_revision !== task.detail.revision ||
    reviewed.object_id !== ref.object_id ||
    reviewed.version !== ref.version ||
    reviewed.content_hash !== ref.content_hash
  ) {
    return "stale_confirmation";
  }
  if (
    task.detail.waiting_reason !==
    (kind === "goal" ? "confirm_goal" : "confirm_package")
  ) {
    return "confirmation_conflict";
  }

  let target = ref;
  if (kind === "goal") {
    task.detail.goal_version = ref;
    transition(task, "RESEARCHING");
  } else {
    const candidates = planFor(task)!.candidates;
    if (
      !("selected_candidate_ids" in body) ||
      new Set(body.selected_candidate_ids).size !==
        body.selected_candidate_ids.length ||
      body.selected_candidate_ids.some(
        (id) => !candidates.some((candidate) => candidate.candidate_id === id),
      )
    ) {
      return "confirmation_conflict";
    }
    target = sampleVersion(id, "package");
    task.detail.package_version = target;
    task.detail.latest_run_id = `${id}-run-1`;
    transition(task, "EXECUTING");
    setStage(task, "environment_setup", "RUNNING");
    appendEvent(task, {
      type: "log",
      run_id: task.detail.latest_run_id,
      payload: { message: "准备 Python 3.11 / pandas 2.2.3（演示）" },
    });
  }
  const result: Schema["ConfirmationResponse"] = {
    task: task.detail,
    confirmation: {
      confirmation_id: `${id}-confirmation-${kind}`,
      task_id: id,
      target_kind: kind === "goal" ? "goal" : "package",
      target,
      channel,
      confirmed_at: task.detail.updated_at,
    },
  };
  task.confirmations = [...(task.confirmations ?? []), result.confirmation];
  persistMocks();
  return result;
}

export async function saveGoal(
  task: MockTask,
  edit: GoalEdit,
  expectedRevision: number,
) {
  const previous = goalFor(task)!;
  const sourceId = `goal-edit-${crypto.randomUUID()}`;
  const fact = (entry: Schema["GoalFact"], before?: Schema["GoalFact"]) =>
    before && entry.value === before.value && entry.level === before.level
      ? structuredClone(before)
      : {
          ...entry,
          level: entry.value ? ("confirmed" as const) : ("unknown" as const),
          source_refs: entry.value ? [sourceId] : [],
        };
  const next = {
    ...previous,
    ...structuredClone(edit),
    goal: fact(edit.goal, previous.goal),
    observed_behavior: fact(edit.observed_behavior, previous.observed_behavior),
    expected_behavior: fact(edit.expected_behavior, previous.expected_behavior),
    acceptance_criteria: edit.acceptance_criteria.map((entry, index) =>
      fact(entry, previous.acceptance_criteria[index]),
    ),
    environment: edit.environment.map((entry) => ({
      ...fact(
        entry,
        previous.environment.find((before) => before.name === entry.name),
      ),
      name: entry.name,
    })),
    version: previous.version + 1,
    created_at: new Date().toISOString(),
  };
  const canonical = (value: unknown): unknown =>
    Array.isArray(value)
      ? value.map(canonical)
      : value && typeof value === "object"
        ? Object.fromEntries(
            Object.entries(value)
              .sort(([a], [b]) => a.localeCompare(b, "en"))
              .map(([key, item]) => [key, canonical(item)]),
          )
        : value;
  const { content_hash: _, created_at: __, ...content } = next;
  next.content_hash = [
    ...new Uint8Array(
      await crypto.subtle.digest(
        "SHA-256",
        new TextEncoder().encode(JSON.stringify(canonical(content))),
      ),
    ),
  ]
    .map((byte) => byte.toString(16).padStart(2, "0"))
    .join("");
  if (
    task.detail.revision !== expectedRevision ||
    task.detail.waiting_reason !== "confirm_goal" ||
    task.detail.goal_version
  )
    return;
  addMessage(task, "user", "编辑并保存目标卡片草稿（演示）", sourceId);
  task.goal = next;
  transition(task, "WAITING_USER", "confirm_goal");
  appendEvent(task, {
    type: "goal.updated",
    payload: {
      version: {
        object_id: next.goal_id,
        version: next.version,
        content_hash: next.content_hash,
      },
    },
  });
  return next;
}

export function controlTask(
  task: MockTask,
  action: "pause" | "resume" | "cancel",
) {
  if (action === "pause" && task.detail.status === "EXECUTING")
    transition(task, "PAUSED");
  else if (action === "resume" && task.detail.status === "PAUSED")
    transition(task, "EXECUTING");
  else if (
    action === "cancel" &&
    ["EXECUTING", "PAUSED"].includes(task.detail.status)
  ) {
    transition(task, "CANCELLING");
    if (task.progress) task.progress.status = "CANCELLED";
    transition(task, "CANCELLED");
  } else return;
  persistMocks();
  return task.detail;
}
export function telemetryFor(task: MockTask): Telemetry {
  const running = task.detail.status === "EXECUTING";
  return {
    diff:
      task.progress?.stage === "solution_execution" ||
      task.progress?.stage === "independent_verification"
        ? '--- a/reproduce.py\n+++ b/reproduce.py\n@@ -1 +1 @@\n-df = pd.read_csv(path)\n+df = pd.read_csv(path, dtype={"id": "Int64"})'
        : "",
    cpu_percent: running ? 24 : 0,
    memory_bytes: running ? 134217728 : 0,
    memory_limit_bytes: 536870912,
    remaining_ms: running ? 45000 : 0,
    tokens: 1200,
    token_limit: goalFor(task)?.budget.max_tokens ?? 4000,
    heartbeat_at: task.detail.updated_at,
  };
}

const nextStage: Partial<
  Record<Schema["ExecutionStage"], Schema["ExecutionStage"]>
> = {
  environment_setup: "baseline_reproduction",
  baseline_reproduction: "solution_execution",
  solution_execution: "independent_verification",
};

export function nextLiveEvent(task: MockTask, after: number) {
  const published = task.events.find((event) => event.seq > after);
  if (published) return published;
  const progress = task.progress;
  if (task.detail.status !== "EXECUTING" || progress?.status !== "RUNNING")
    return;
  if (after > (task.events.at(-1)?.seq ?? 0)) return;
  const stage = progress.stage && nextStage[progress.stage];
  if (stage) return setStage(task, stage, "RUNNING");
  if (task.sampleLogs === 2) return;
  return appendEvent(task, {
    type: "log",
    run_id: progress.run_id,
    payload: {
      message:
        task.sampleLogs++ === 0
          ? "实时样例：核对 id.dtype 和缺失值位置"
          : "实时样例：检查完成，id.dtype 为 Int64",
    },
  });
}
