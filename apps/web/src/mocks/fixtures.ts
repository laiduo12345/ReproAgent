import {
  taskStatuses,
  type DemoTask,
  type DemoTaskDetail,
  type TaskEvent,
} from "../api/demo";
const titles = [
  "配置启动异常",
  "审阅 CSV 复现目标",
  "NumPy 依赖冲突研究",
  "pandas CSV Int64 类型转换异常",
  "编码异常调查",
  "停止配置实验",
  "已取消的依赖实验",
  "CSV 修复验证",
  "环境准备失败",
];
const createdAt = "2026-12-08T02:00:00Z";
const flowId = "demo-flow";
const tasks: DemoTask[] = taskStatuses.map((status, index) => ({
  id: `demo-${index + 1}`,
  title: titles[index],
  status,
  ...(status === "WAITING_USER"
    ? { waiting_reason: "confirm_goal" as const }
    : {}),
  updated_at: createdAt,
}));
tasks.push(
  ...(
    [
      "confirm_package",
      "budget_exhausted",
      "plan_change",
      "recovery_uncertain",
    ] as const
  ).map((reason, index) => ({
    id: `waiting-${index}`,
    title: `人工决策示例 · ${reason}`,
    status: "WAITING_USER" as const,
    waiting_reason: reason,
    updated_at: createdAt,
  })),
);

const flowSteps: Pick<
  DemoTaskDetail,
  "status" | "waiting_reason" | "demo_next_action"
>[] = [
  { status: "CREATED", demo_next_action: "生成待确认目标" },
  {
    status: "WAITING_USER",
    waiting_reason: "confirm_goal",
    demo_next_action: "确认目标",
  },
  { status: "RESEARCHING", demo_next_action: "生成待确认方案" },
  {
    status: "WAITING_USER",
    waiting_reason: "confirm_package",
    demo_next_action: "确认方案",
  },
  { status: "EXECUTING", demo_next_action: "暂停实验" },
  { status: "PAUSED", demo_next_action: "恢复实验" },
  { status: "EXECUTING", demo_next_action: "完成实验" },
  { status: "COMPLETED" },
];
let flowRevision = 0;
let flowUpdatedAt = createdAt;

function flowTask(): DemoTaskDetail {
  return {
    ...flowSteps[flowRevision],
    id: flowId,
    title: "pandas CSV Int64 任务流转演示",
    revision: flowRevision,
    created_at: createdAt,
    updated_at: flowUpdatedAt,
  };
}

export function listTasks(): DemoTask[] {
  const { id, title, status, waiting_reason, updated_at } = flowTask();
  return [{ id, title, status, waiting_reason, updated_at }, ...tasks];
}

export function taskFor(id: string): DemoTaskDetail | undefined {
  if (id === flowId) return flowTask();
  const task = tasks.find((task) => task.id === id);
  if (task) return { ...task, created_at: createdAt, revision: 0 };
}

export function advanceFlow(
  id: string,
  revision: number,
): DemoTaskDetail | undefined {
  if (
    id !== flowId ||
    revision !== flowRevision ||
    !flowSteps[flowRevision].demo_next_action
  )
    return;
  flowRevision += 1;
  flowUpdatedAt = new Date().toISOString();
  return flowTask();
}

const historyLength = 6;
const publishedSeq = new Map<string, number>();

export function publishedThrough(taskId: string): number {
  return publishedSeq.get(taskId) ?? historyLength;
}

export function publishEvent(event: TaskEvent) {
  const previous = publishedThrough(event.task_id);
  if (event.seq > previous) publishedSeq.set(event.task_id, event.seq);
}

export function eventsFor(taskId: string): TaskEvent[] {
  return [
    "准备隔离环境（示例）",
    "Python 3.12 / pandas 2.2",
    "基线：ValueError: cannot convert float NaN to integer",
    "已冻结基线（示例）",
    "方案：使用 nullable Int64",
    "独立验证等待接入",
    "实时样例：开始逐项检查 Oracle",
    "实时样例：日志推送结束",
  ].map((message, index) => ({
    event_id: `${taskId}-event-${index + 1}`,
    seq: index + 1,
    task_id: taskId,
    run_id: `${taskId}-run-1`,
    type: "log",
    timestamp: `2026-12-08T02:00:0${index}Z`,
    payload: { message },
  }));
}
