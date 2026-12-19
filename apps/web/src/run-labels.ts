import type { Schema } from "./api/contracts";

type Candidate = Pick<Schema["CandidateSolution"], "candidate_id" | "title">;
type Attempt = { attemptId: string; candidateId: string };
type Run = Schema["RunSummary"];

// The history endpoint returns the newest run first, also breaking timestamp ties.
export function runNumber(id: string, runs: Run[]) {
  const index = runs.findIndex(run => run.run_id === id);
  return index < 0 ? "运行记录" : `第 ${runs.length - index} 次运行`;
}

export function runLabel(run: Run, runs: Run[]) {
  const version = run.package_version ? " · 资料包 v" + run.package_version.version : "";
  return runNumber(run.run_id, runs) + " · " + new Date(run.created_at).toLocaleString() + version;
}

export function candidateLabel(id: string, candidates: Candidate[], selected: string[]) {
  const candidate = candidates.find(c => c.candidate_id === id);
  const title = candidate?.title.trim();
  if (title && candidates.filter(c => c.title.trim() === title).length === 1) return title;
  const number = candidate ? candidates.indexOf(candidate) + 1 : selected.indexOf(id) + 1;
  const fallback = number ? "方案 " + number : "方案信息暂不可用";
  return title ? title + "（" + fallback + "）" : fallback;
}

export function attemptLabels(rows: Attempt[], candidates: Candidate[], compact = false) {
  const repeated = new Set<string>();
  const seen = new Set<string>();
  for (const { candidateId } of rows) {
    if (seen.has(candidateId)) repeated.add(candidateId);
    seen.add(candidateId);
  }
  const ids = [...seen];
  const counts = new Map<string, number>();
  const labels = new Map<string, string>();
  for (const { attemptId, candidateId } of rows) {
    const n = (counts.get(candidateId) ?? 0) + 1;
    counts.set(candidateId, n);
    const ordinal = !compact || repeated.has(candidateId) ? ` · 第 ${n} 次尝试` : "";
    labels.set(attemptId, candidateLabel(candidateId, candidates, ids) + ordinal);
  }
  return labels;
}
