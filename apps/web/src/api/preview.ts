import { isMock } from "./client";
import type { Schema } from "./contracts";

// Mock-only adapters, including richer draft editing and telemetry beyond the formal API.
export interface Telemetry {
  diff: string;
  cpu_percent: number;
  memory_bytes: number;
  memory_limit_bytes: number;
  remaining_ms: number;
  tokens: number;
  token_limit: number;
  heartbeat_at: string;
}
export type GoalEdit = Pick<
  Schema["GoalCardVersion"],
  | "goal"
  | "observed_behavior"
  | "expected_behavior"
  | "acceptance_criteria"
  | "environment"
  | "budget"
  | "research_mode"
  | "specified_solution"
>;
async function mockRequest<T>(
  id: string,
  path: string,
  body?: unknown,
): Promise<T> {
  if (!isMock)
    throw new Error("此能力的正式接口尚未定义，请等待 Part 2 接入。");
  const response = await fetch(
    `/api/mock/tasks/${encodeURIComponent(id)}/${path}`,
    body === undefined
      ? undefined
      : {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(body),
        },
  );
  if (!response.ok) {
    const error = await response.json();
    throw new Error(
      error.detail?.message ?? `请求失败（HTTP ${response.status}）`,
    );
  }
  return response.json();
}
export const preview = {
  saveGoal: (id: string, edit: GoalEdit, revision: number) =>
    mockRequest<Schema["GoalCardVersion"]>(id, "goal", {
      edit,
      expected_revision: revision,
    }),
  attach: (id: string, file: { name: string; text: string; size: number }) =>
    mockRequest<Schema["TaskMessage"]>(id, "attachments", file),
  importUrl: (id: string, url: string) =>
    mockRequest<Schema["TaskMessage"]>(id, "import-url", { url }),
  control: (
    id: string,
    action: "pause" | "resume" | "cancel",
    revision: number,
  ) =>
    mockRequest<Schema["TaskDetail"]>(id, "control", {
      action,
      expected_revision: revision,
    }),
  telemetry: (id: string) => mockRequest<Telemetry>(id, "telemetry"),
};
