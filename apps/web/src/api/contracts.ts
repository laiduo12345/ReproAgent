import type { components } from "./generated";

export type Schema = components["schemas"];
export type TaskStatus = Schema["TaskStatus"];
export type WaitingReason = Schema["WaitingReason"];
export type FactLevel = Schema["FactLevel"];
export type Verdict = Schema["VerificationVerdict"];
export type TaskEvent = Schema["TaskEvent"];

export function goalReference(goal: Schema["GoalCardVersion"]): Schema["VersionRef"] {
  const { goal_id, version, content_hash } = goal;
  return { object_id: goal_id, version, content_hash };
}
