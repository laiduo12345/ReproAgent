import { queryOptions } from "@tanstack/react-query";
import { readArtifactText } from "./artifacts";
import { api } from "./client";
import type { Schema } from "./contracts";

type Artifact = Schema["ArtifactRef"];

export interface RunAttempt {
  attemptId: string;
  candidateId: string;
  error?: string;
  logs: Artifact[];
  artifact: Artifact | null;
}

export function reportQuery(taskId: string, runId: string) {
  return queryOptions({
    queryKey: ["report", taskId, runId],
    retry: false,
    queryFn: async () => {
      const report = await api.report(taskId, runId);
      if (report.run_id !== runId) throw new Error("报告与当前运行不匹配。");
      return report;
    },
  });
}

export function reportFileQuery(taskId: string, runId: string, ref?: Artifact) {
  return queryOptions({
    queryKey: ["report-file", taskId, runId, ref?.artifact_id, ref?.sha256],
    enabled: !!ref,
    retry: false,
    queryFn: async ({ signal }) => {
      if (!ref) throw new Error("报告尚未发布。");
      return parseReportFile(await readArtifactText(taskId, ref, signal), taskId, runId);
    },
  });
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

export function isArtifact(ref: unknown): ref is Artifact {
  return isRecord(ref) &&
    typeof ref.artifact_id === "string" && ref.artifact_id.length > 0 &&
    typeof ref.sha256 === "string" && /^[a-f0-9]{64}$/.test(ref.sha256) &&
    typeof ref.size_bytes === "number" && Number.isSafeInteger(ref.size_bytes) && ref.size_bytes >= 0;
}

export function artifactList(value: unknown): Artifact[] {
  if (value === undefined) return [];
  if (!Array.isArray(value) || !value.every(isArtifact)) {
    throw new Error("报告中的工件引用格式不正确。");
  }
  return value;
}

// Execution can display the patches even when the verification section is unavailable.
export function parseReportFile(text: string, taskId: string, runId: string) {
  const value: unknown = JSON.parse(text);
  if (
    !isRecord(value) ||
    value.run_id !== runId ||
    !(
      (value.schema_version === 1 && value.task_id === taskId) ||
      (value.mode === "stub" && value.schema_version == null && isRecord(value.baseline) &&
        (value.task_id == null || value.task_id === taskId))
    ) ||
    !Array.isArray(value.attempts) ||
    (value.baseline != null && (!isRecord(value.baseline) ||
      value.baseline.task_id !== taskId || value.baseline.run_id !== runId))
  ) {
    throw new Error("报告格式或任务、运行编号不匹配。");
  }
  const baseline = value.baseline;
  const attempts = value.attempts.map((attempt: unknown): RunAttempt => {
    if (
      !isRecord(attempt) ||
      typeof attempt.attempt_id !== "string" || !attempt.attempt_id ||
      typeof attempt.candidate_id !== "string" || !attempt.candidate_id ||
      (attempt.run_id != null && attempt.run_id !== runId) ||
      (isRecord(baseline) && attempt.baseline_id !== baseline.baseline_id)
    ) {
      throw new Error("报告中的方案执行记录格式不正确。");
    }
    const ids = {
      attemptId: attempt.attempt_id,
      candidateId: attempt.candidate_id,
      logs: artifactList(attempt.artifacts),
    };
    if (attempt.patch == null) return { ...ids, artifact: null };
    if (!isArtifact(attempt.patch)) {
      return { ...ids, artifact: null, error: "本次尝试的补丁引用格式不正确。" };
    }
    return { ...ids, artifact: attempt.patch };
  });
  return { document: value, attempts };
}
