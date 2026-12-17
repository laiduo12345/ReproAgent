import { useState } from "react";
import type { Schema } from "./api/contracts";
import { archivedAttempts, frozenOracle } from "./api/report";
import { RunBill } from "./Billing";
import { Panel, StatusBadge, verdictLabels } from "./components";
import { ArchivedFiles, ArchiveNotice, ReportFile } from "./ReportFile";
import { AssertionCell, stageLabels } from "./VerificationChecks";

type Run = Schema["RunDetail"];
type Result = Schema["VerificationResult"];
type Versions = Schema["ResearchVersions"];

export function FrozenCriteria({ run, versions }: { run: Run; versions?: Versions }) {
  const oracle = frozenOracle(run, versions);
  return <details className="space-y-1 text-xs leading-5 text-ink-secondary">
    <summary className="cursor-pointer text-indigo-300">
      冻结判据 · {oracle ? oracle.oracle_id : "暂无法核对"}
    </summary>
    {run.package_version && <p>资料包 v{run.package_version.version} · {run.package_version.object_id}
      <br />SHA-256 {run.package_version.content_hash}</p>}
    {oracle ? <>
      <p>判据摘要 {oracle.bundle_hash}</p>
      <p>故障 · {oracle.failure_assertions.join("、") || "执行时生成并验证"}</p>
      <p>验收 · {oracle.acceptance_assertions.join("、") || "无"}</p>
      <p>回归 · {oracle.regression_assertions.join("、") || "无"}</p>
    </> : <p>未找到与本次运行匹配的冻结判据。</p>}
  </details>;
}

const stages = [
  ["environment_setup", "环境准备"],
  ["baseline_reproduction", "基线复现"],
  ["fix_verification", "独立验证"],
] as const;

function AssertionDiff({ left, right }: { left: Result; right: Result }) {
  const groups = stages.map(([key, name]) => {
    const a = left[key], b = right[key];
    const first = new Map(a.assertions.map(item => [item.assertion_id, item]));
    const second = new Map(b.assertions.map(item => [item.assertion_id, item]));
    const rows = [...new Set([...first.keys(), ...second.keys()])].map(id => {
      const x = first.get(id), y = second.get(id);
      const change = !x ? "仅右侧" : !y ? "仅左侧" : x.passed !== y.passed ? "结果变化" :
        (x.expected ?? null) !== (y.expected ?? null) ? "预期变化" :
        (x.observed ?? null) !== (y.observed ?? null) ? "实际值变化" : null;
      return { id, x, y, change };
    });
    return { key, name, a, b, rows };
  });
  const rows = groups.flatMap(group => group.rows);
  return <Panel title="断言差异" noPadding
    subtitle={rows.length ? `共 ${rows.length} 项，${rows.filter(r => r.change).length} 项有差异。按阶段和断言编号对齐。` : "两次验证均未返回断言。"}>
    <table aria-label="断言差异" className="w-full table-fixed text-left text-xs leading-relaxed">
      <thead><tr className="text-ink-secondary">
        <th className="w-1/4 p-3">阶段 / 断言</th><th className="p-3">所选运行</th><th className="p-3">对比运行</th>
      </tr></thead>
      {groups.map(({ key, name, a, b, rows }) =>
        <tbody key={key} className="divide-y divide-border">
          <tr className="bg-canvas">
            <th className="p-3 font-medium">{name}</th>
            <td className="p-3">{stageLabels[a.status]}</td>
            <td className="p-3">{stageLabels[b.status]}</td>
          </tr>
          {rows.map(({ id, x, y, change }) =>
            <tr key={id} className={change ? "bg-amber-500/5" : ""}>
              <th scope="row" className="p-3 align-top font-normal">{id}
                {change && <span className="block text-amber-200">{change}</span>}
              </th>
              <AssertionCell item={x} baseline={key === "baseline_reproduction"} />
              <AssertionCell item={y} baseline={key === "baseline_reproduction"} />
            </tr>)}
        </tbody>)}
    </table>
  </Panel>;
}

function side(run: Run, primary: Result, choice: string) {
  const attempts = archivedAttempts(run);
  const picked = attempts.find(a => a.attemptId === (choice || primary.attempt_id));
  return { run, attempts, picked, result: picked?.result ?? primary };
}

export function RunComparison({ task, left, right, versions }: {
  task: Schema["TaskDetail"]; left: Run; right: Run; versions?: Versions;
}) {
  const [choices, setChoices] = useState(["", ""]);
  if (!left.verification || !right.verification) return <p>所选运行尚无可对比的验证记录。</p>;
  const sides = [side(left, left.verification, choices[0]), side(right, right.verification, choices[1])];
  const names = ["所选运行", "对比运行"];
  const columns = "grid grid-cols-1 gap-3 @min-[620px]/task:grid-cols-2";
  return <section aria-label="运行对比" className="space-y-4 text-xs">
    <div className={columns}>
      {sides.map(({ run, attempts, picked, result }, i) =>
        <section key={run.run_id} aria-label={names[i]} className="min-w-0 space-y-2 rounded-xl border border-border bg-surface p-4 leading-5">
          <div className="flex flex-wrap items-center gap-2">
            <h3 className="font-semibold">{names[i]} · 主裁决</h3>
            <StatusBadge status={run.verification!.verdict} />
            {run.package_version && <span>资料包 v{run.package_version.version}</span>}
          </div>
          <p className="font-mono text-ink-secondary">{run.run_id}</p>
          <FrozenCriteria run={run} versions={versions} />
          <ArchiveNotice run={run} oracle={frozenOracle(run, versions)} />
          {attempts.length > 1 ? <select className="w-full rounded-lg border border-border-strong bg-canvas p-2"
            aria-label={names[i] + "的方案与尝试"} value={picked?.attemptId ?? ""}
            onChange={event => setChoices(choices.map((v, index) => i === index ? event.target.value : v))}>
            {attempts.map(a => <option key={a.attemptId} value={a.attemptId}>
              {a.attemptId === run.verification?.attempt_id && "主裁决 · "}{a.candidateId} · {verdictLabels[a.result.verdict]} · {a.attemptId}
            </option>)}
          </select> : <p>{picked?.candidateId ?? result.attempt_id ?? "仅基线"}</p>}
          {picked && picked.attemptId !== run.verification?.attempt_id &&
            <p>所选尝试 · <StatusBadge status={picked.result.verdict} /></p>}
          <p>适用条件 · {result.conditions.join("、") || "未提供"}</p>
          <p>未验证范围 · {result.unverified_boundaries.join("、") || "未提供"}</p>
        </section>)}
    </div>
    <AssertionDiff left={sides[0].result} right={sides[1].result} />
    <div className={columns}>
      {sides.map(({ run, picked }, i) =>
        <div key={run.run_id} className="min-w-0 space-y-3">
          <RunBill task={task} runId={run.run_id} compare={names[i]} />
          <Panel title={names[i] + "的文件"} subtitle={run.run_id}>
            <ArchivedFiles value={run.artifacts}>
              {picked?.artifact && <ReportFile key={picked.attemptId} taskId={task.id} name="方案补丁" file={picked.artifact} patch />}
              {run.report && <ReportFile taskId={task.id} name="原始报告" file={run.report} />}
              {run.reproduction_package && <ReportFile taskId={task.id} name="复现包" file={run.reproduction_package} packageRun={run.run_id} />}
            </ArchivedFiles>
          </Panel>
        </div>)}
    </div>
  </section>;
}
