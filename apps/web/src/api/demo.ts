// Mock types for the M0 UI. The formal API types are generated separately.
export const taskStatuses = [
  "CREATED",
  "WAITING_USER",
  "RESEARCHING",
  "EXECUTING",
  "PAUSED",
  "CANCELLING",
  "CANCELLED",
  "COMPLETED",
  "FAILED",
] as const;
export type TaskStatus = (typeof taskStatuses)[number];
export type FactLevel = "confirmed" | "inferred" | "unknown";
export type Verdict =
  | "VERIFIED_CONDITIONAL"
  | "REPRODUCED_UNRESOLVED"
  | "NOT_REPRODUCED"
  | "INCONCLUSIVE"
  | "ENVIRONMENT_UNSUPPORTED";
export type WaitingReason =
  | "confirm_goal"
  | "confirm_package"
  | "budget_exhausted"
  | "plan_change"
  | "recovery_uncertain";
export interface DemoTask {
  id: string;
  title: string;
  status: TaskStatus;
  waiting_reason?: WaitingReason;
  updated_at: string;
}
export interface DemoTaskDetail extends DemoTask {
  created_at: string;
  revision: number;
  demo_next_action?: string;
}
export interface TaskEvent {
  event_id: string;
  seq: number;
  task_id: string;
  run_id: string;
  type: "log";
  timestamp: string;
  payload: { message: string };
}
export interface EventPage {
  items: TaskEvent[];
  next_cursor: string | null;
}
export function mergeEvents(current: TaskEvent[], incoming: TaskEvent[]) {
  return [
    ...new Map(
      [...current, ...incoming].map((event) => [event.event_id, event]),
    ).values(),
  ].sort((a, b) => a.seq - b.seq);
}
