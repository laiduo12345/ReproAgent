import { taskStatuses, type DemoTask, type TaskEvent } from "../api/demo";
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
export const tasks: DemoTask[] = taskStatuses.map((status, index) => ({
  id: `demo-${index + 1}`,
  title: titles[index],
  status,
  ...(status === "WAITING_USER"
    ? { waiting_reason: "confirm_goal" as const }
    : {}),
  updated_at: "2026-12-08T02:00:00Z",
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
    updated_at: "2026-12-08T02:00:00Z",
  })),
);
export function eventsFor(taskId: string): TaskEvent[] {
  return [
    "准备隔离环境（示例）",
    "Python 3.12 / pandas 2.2",
    "基线：ValueError: cannot convert float NaN to integer",
    "已冻结基线（示例）",
    "方案：使用 nullable Int64",
    "独立验证等待接入",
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
