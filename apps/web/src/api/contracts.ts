import type { components } from "./generated";

export type Schema = components["schemas"];
export type TaskStatus = Schema["TaskStatus"];
export type FactLevel = Schema["FactLevel"];
export type Verdict = Schema["VerificationVerdict"];
export type TaskEvent = Schema["TaskEvent"];

export function mergeEvents(current: TaskEvent[], incoming: TaskEvent[]) {
  return [
    ...new Map(
      [...current, ...incoming].map((event) => [event.event_id, event]),
    ).values(),
  ].sort((a, b) => a.seq - b.seq);
}
