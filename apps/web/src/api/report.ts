import type { Schema, Verdict } from "./contracts";
import { artifactList, isArtifact, isRecord, type parseReportFile } from "./execution-artifacts";

type Version = Schema["VersionRef"];
type Verification = Schema["VerificationResult"];
const verdicts: Verdict[] = [
  "VERIFIED_CONDITIONAL", "REPRODUCED_UNRESOLVED", "NOT_REPRODUCED",
  "INCONCLUSIVE", "ENVIRONMENT_UNSUPPORTED",
];

function strings(list: unknown): list is string[] {
  return Array.isArray(list) && list.every((item) => typeof item === "string");
}

function isStage(stage: unknown): stage is Schema["VerificationStage"] {
  return isRecord(stage) &&
    typeof stage.status === "string" &&
    ["NOT_RUN", "PASSED", "FAILED", "INCONCLUSIVE"].includes(stage.status) &&
    (stage.detail == null || typeof stage.detail === "string") &&
    Array.isArray(stage.artifacts) && stage.artifacts.every(isArtifact) &&
    (stage.supplements == null || (Array.isArray(stage.supplements) && stage.supplements.every(s =>
      isRecord(s) && typeof s.version === "number" && typeof s.reason === "string" && isArtifact(s.source)))) &&
    Array.isArray(stage.assertions) && stage.assertions.every((a: unknown) =>
      isRecord(a) && typeof a.assertion_id === "string" && typeof a.passed === "boolean" &&
      (a.observed == null || typeof a.observed === "string") &&
      (a.expected == null || typeof a.expected === "string") &&
      (a.layer == null || a.layer === "system" || a.layer === "business") &&
      (a.rule == null || (isRecord(a.rule) && typeof a.rule.input === "string" && typeof a.rule.basis === "string" &&
        (a.rule.mode === "explicit" || a.rule.mode === "reference" || a.rule.mode === "exploratory"))) &&
      (a.evidence == null || isArtifact(a.evidence))
    );
}

function isVerification(v: unknown): v is Verification {
  return isRecord(v) && typeof v.verification_id === "string" &&
    (v.attempt_id == null || typeof v.attempt_id === "string") &&
    typeof v.baseline_id === "string" && verdicts.some((code) => code === v.verdict) &&
    strings(v.conditions) && strings(v.unverified_boundaries) &&
    isStage(v.environment_setup) && isStage(v.baseline_reproduction) && isStage(v.fix_verification);
}

export function sameVersion(value: unknown, ref?: Version | null) {
  return !!ref && isRecord(value) && value.object_id === ref.object_id &&
    value.version === ref.version && value.content_hash === ref.content_hash;
}

export function frozenPackage(
  run: Pick<Schema["RunSummary"], "task_id" | "run_id" | "package_version">,
  versions?: Schema["ResearchVersions"],
) {
  const ref = run.package_version;
  return versions?.packages.find(({ package: pkg, run_ids }) =>
    ref && pkg.task_id === run.task_id && run_ids.includes(run.run_id) &&
    pkg.package_id === ref.object_id && pkg.version === ref.version && pkg.content_hash === ref.content_hash
  )?.package;
}

export function frozenOracle(run: Schema["RunSummary"], versions?: Schema["ResearchVersions"]) {
  return frozenPackage(run, versions)?.verification_oracle;
}

export function archivedAttempts(run: Schema["RunDetail"]) {
  return run.attempts.flatMap(({ attempt, verification }) =>
    verification && attempt.run_id === run.run_id && verification.attempt_id === attempt.attempt_id &&
    verification.baseline_id === attempt.baseline_id && verification.baseline_id === run.verification?.baseline_id
      ? [{ attemptId: attempt.attempt_id, candidateId: attempt.candidate_id, result: verification,
        artifact: attempt.patch ?? null, logs: attempt.artifacts, error: undefined }]
      : []);
}

export function matchingPlan(task: Schema["TaskDetail"], plan?: Schema["PlanDraft"] | null) {
  const frozen = task.package_version;
  // Freezing adds the selection and the Oracle, so the draft has a different hash.
  if (plan && frozen && sameVersion(plan.goal_version, task.goal_version) &&
    plan.reference.object_id === frozen.object_id && plan.reference.version === frozen.version) {
    return plan;
  }
}

export function reportDetails(
  { document: doc, attempts }: ReturnType<typeof parseReportFile>,
  primary: Verification,
  frozen?: Version | null,
) {
  const baseline = doc.baseline;
  const results = doc.verifications;
  if (!isRecord(baseline) || baseline.baseline_id !== primary.baseline_id ||
      !sameVersion(baseline.package_version, frozen) ||
      (doc.schema_version === 1 && doc.primary_verification_id !== primary.verification_id) ||
      !Array.isArray(results) || !results.every(isVerification)) {
    throw new Error("报告格式、基线或资料包版本与本次运行不符。");
  }

  const byAttempt = new Map<string, Verification>();
  const ids = new Set<string>();
  for (const result of results) {
    if (result.baseline_id !== primary.baseline_id || ids.has(result.verification_id) ||
        (result.attempt_id == null ? attempts.length > 0 : byAttempt.has(result.attempt_id))) {
      throw new Error("验证记录与基线或尝试编号不匹配。");
    }
    ids.add(result.verification_id);
    if (result.attempt_id != null) byAttempt.set(result.attempt_id, result);
  }
  const main = results.find((v) => v.verification_id === primary.verification_id);
  if (!main || main.verdict !== primary.verdict || main.attempt_id !== primary.attempt_id ||
      results.length !== Math.max(1, attempts.length)) {
    throw new Error("验证记录与报告摘要不一致。");
  }
  const rows = attempts.map((attempt) => {
    const result = byAttempt.get(attempt.attemptId);
    if (!result) throw new Error("未找到与方案尝试对应的独立验证记录。");
    byAttempt.delete(attempt.attemptId);
    return { ...attempt, result: result.verification_id === primary.verification_id ? primary : result };
  });
  const changes = new Map<string, string[]>();
  if (isRecord(doc.environment_changes)) {
    for (const row of rows) {
      const lines = doc.environment_changes[row.attemptId];
      if (strings(lines)) changes.set(row.attemptId, lines);
    }
  }
  return {
    changes,
    stub: doc.mode === "stub" && doc.schema_version == null,
    baselineLogs: artifactList(doc.baseline_logs ?? baseline.artifacts),
    rows,
  };
}
