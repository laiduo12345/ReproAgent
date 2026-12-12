import type { Schema } from "../api/contracts";
import { sampleReport } from "./pandas";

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

export async function buildReport(taskId: string, runId: string, selected = Object.keys(patches)) {
  const files = new Map<string, string>();
  async function publish(id: string, content: string): Promise<Schema["ArtifactRef"]> {
    const bytes = new TextEncoder().encode(content);
    const hash = await crypto.subtle.digest("SHA-256", bytes);
    files.set(id, content);
    return {
      artifact_id: id,
      size_bytes: bytes.byteLength,
      sha256: Array.from(new Uint8Array(hash), (b) => b.toString(16).padStart(2, "0")).join(""),
    };
  }
  const attempts = await Promise.all(
    selected.map(async (candidate_id, index) => ({
      attempt_id: runId + "-attempt" + (index ? "-" + (index + 1) : ""),
      candidate_id,
      run_id: runId,
      patch: await publish(candidate_id + ".patch", patches[candidate_id]),
    })),
  );
  const report = await publish(
    "report.json",
    JSON.stringify({
      schema_version: 1,
      task_id: taskId,
      run_id: runId,
      attempts,
    }),
  );
  const response = sampleReport(runId, report);
  response.artifacts = [report, ...attempts.map((a) => a.patch)];
  return { response, files };
}
