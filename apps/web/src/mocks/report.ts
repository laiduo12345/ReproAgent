import type { Schema } from "../api/contracts";
import { sampleReport, sampleVersion } from "./pandas";

const patches: Record<string, string> = {
  "read-int64": [
    "--- a/reproduce.py",
    "+++ b/reproduce.py",
    "@@ -1,3 +1,3 @@",
    " import pandas as pd",
    '-df = pd.read_csv("sample.csv")',
    '+df = pd.read_csv("sample.csv", dtype={"id": "Int64"})',
    " print(df.dtypes)",
    "",
  ].join("\n"),
  "convert-int64": [
    "--- a/reproduce.py",
    "+++ b/reproduce.py",
    "@@ -2,2 +2,3 @@",
    ' df = pd.read_csv("sample.csv")',
    '+df["id"] = df["id"].astype("Int64")',
    " print(df.dtypes)",
    "",
  ].join("\n"),
};

patches["array-int64"] = patches["convert-int64"].replace('df["id"].astype("Int64")', 'pd.array(df["id"], dtype="Int64")');

export const defaultSelection = ["read-int64", "convert-int64"];
export const attemptId = (runId: string, index: number) => runId + "-attempt" + (index ? "-" + (index + 1) : "");

export async function buildReport(taskId: string, runId: string, selected = defaultSelection, separateFiles = false,
  version = sampleVersion(taskId, "package")) {
  const files = new Map<string, string>();
  async function publish(id: string, content: string): Promise<Schema["ArtifactRef"]> {
    if (separateFiles) id = runId + "-" + id;
    const bytes = new TextEncoder().encode(content);
    const hash = await crypto.subtle.digest("SHA-256", bytes);
    files.set(id, content);
    return {
      artifact_id: id,
      size_bytes: bytes.byteLength,
      sha256: Array.from(new Uint8Array(hash), (b) => b.toString(16).padStart(2, "0")).join(""),
    };
  }
  const baseline = {
    task_id: taskId, run_id: runId, baseline_id: runId + "-baseline",
    package_version: version,
    artifacts: [await publish("baseline.log", "id.dtype = float64")],
  };
  const attempts = await Promise.all(
    selected.map(async (candidate_id, index) => ({
      attempt_id: attemptId(runId, index),
      candidate_id,
      run_id: runId,
      baseline_id: baseline.baseline_id,
      artifacts: [await publish(candidate_id + ".log", "Applied " + candidate_id)],
      patch: await publish(candidate_id + ".patch", patches[candidate_id]),
    })),
  );
  const verifications = await Promise.all(attempts.map(async (attempt, i) => {
    const evidence = await publish(attempt.candidate_id + ".txt", i ? "No result" : "id.dtype = Int64");
    const result = sampleReport(runId, evidence).verification;
    result.attempt_id = attempt.attempt_id;
    result.verification_id = attempt.attempt_id + "-verification";
    if (i) {
      result.verdict = "INCONCLUSIVE";
      result.fix_verification = { status: "INCONCLUSIVE", assertions: [], artifacts: [evidence] };
      result.unverified_boundaries = ["未取得此方案的断言结果。"];
    } else {
      result.fix_verification.assertions[0].evidence = evidence;
    }
    return result;
  }));
  const report = await publish(
    "report.json",
    JSON.stringify({
      schema_version: 1,
      task_id: taskId,
      run_id: runId,
      baseline,
      baseline_logs: baseline.artifacts,
      primary_verification_id: verifications[0].verification_id,
      verifications,
      attempts,
    }),
  );
  const response = sampleReport(runId, report);
  if (separateFiles && response.reproduction_package)
    response.reproduction_package.artifact_id = runId + "-reproduction.zip";
  response.verification = verifications[0];
  response.artifacts = [report, ...attempts.map((a) => a.patch)];
  return { response, files, attempts, verifications };
}
