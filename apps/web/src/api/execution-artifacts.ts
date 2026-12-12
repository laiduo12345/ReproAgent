import type { Schema } from "./contracts";

export interface RunAttempt {
  attemptId: string;
  candidateId: string;
  error?: string;
  artifact: Schema["ArtifactRef"] | null;
}

// The downloaded report is an external file, not the typed ReportResponse.
export function reportAttempts(text: string, taskId: string, runId: string): RunAttempt[] {
  const value: unknown = JSON.parse(text);
  if (
    !isRecord(value) ||
    value.run_id !== runId ||
    !(
      (value.schema_version === 1 && value.task_id === taskId) ||
      (value.mode === "stub" && (value.task_id == null || value.task_id === taskId))
    ) ||
    !Array.isArray(value.attempts)
  ) {
    throw new Error("报告格式或任务/运行编号不匹配，无法读取补丁。");
  }
  return value.attempts.map((attempt): RunAttempt => {
    if (
      !isRecord(attempt) ||
      typeof attempt.attempt_id !== "string" ||
      typeof attempt.candidate_id !== "string"
    ) {
      throw new Error("报告中的方案执行记录格式不正确。");
    }
    const ids = { attemptId: attempt.attempt_id, candidateId: attempt.candidate_id };
    if (attempt.patch == null) return { ...ids, artifact: null };
    const ref = attempt.patch;
    if (
      !isRecord(ref) ||
      typeof ref.artifact_id !== "string" ||
      !ref.artifact_id ||
      typeof ref.sha256 !== "string" ||
      !/^[a-f0-9]{64}$/.test(ref.sha256) ||
      !Number.isSafeInteger(ref.size_bytes) ||
      (ref.size_bytes as number) < 0
    ) {
      return { ...ids, artifact: null, error: "本次尝试的补丁引用格式不正确。" };
    }
    return { ...ids, artifact: ref as Schema["ArtifactRef"] };
  });
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}
