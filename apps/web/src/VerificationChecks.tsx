import type { Schema } from "./api/contracts";
import { Panel } from "./components";
import { FileList, ReportFile } from "./ReportFile";

type Assertion = Schema["AssertionResult"];
export const stageLabels = {
  PASSED: "通过",
  FAILED: "失败",
  INCONCLUSIVE: "证据不足",
  NOT_RUN: "未运行",
};
const systemChecks: Record<string, string> = {
  "system.runtime": "运行环境",
  "system.fixed": "固定依赖",
  "system.files": "文件变更",
  "system.dependencies": "依赖变更",
  "system.variables": "环境变量变更",
  "system.trigger": "原始故障消失",
  "system.repeat": "补充检查后复跑",
};

const stageColors = {
  PASSED: "text-emerald-300",
  FAILED: "text-rose-300",
  INCONCLUSIVE: "text-amber-300",
  NOT_RUN: "text-ink-muted",
};

export function AssertionCell({ item, baseline }: { item?: Assertion; baseline?: boolean }) {
  if (!item) return <td className="p-3 text-ink-muted">无此项</td>;
  return (
    <td className="space-y-1 p-3 align-top">
      <p className={item.passed ? "text-emerald-300" : "text-rose-300"}>
        {baseline ? (item.passed ? "观察到故障" : "未满足故障断言") : item.passed ? "通过" : "失败"}
      </p>
      {item.rule && <>
        <p className="text-indigo-200">{item.rule.mode === "exploratory" ? "运行后补充检查" :
          item.rule.mode === "explicit" ? "明确答案" : "独立计算"}</p>
        <p>输入 · {item.rule.input}</p><p>依据 · {item.rule.basis}</p>
      </>}
      {item.expected != null && <p className="text-ink-muted">预期 {item.expected}</p>}
      {item.observed != null && <p>实际 {item.observed}</p>}
    </td>
  );
}

export function VerificationChecks({ result, taskId }: {
  result: Schema["VerificationResult"];
  taskId: string;
}) {
  const stages = [
    ["环境准备", result.environment_setup],
    ["基线复现", result.baseline_reproduction],
    ["独立验证", result.fix_verification],
  ] as const;
  const baseline = new Map(result.baseline_reproduction.assertions.map((a) => [a.assertion_id, a]));
  const fix = new Map(result.fix_verification.assertions.map((a) => [a.assertion_id, a]));
  const ids = [...new Set([...baseline.keys(), ...fix.keys()])];
  const layered = [...fix.values()].some(item => item.layer) && ![...baseline.keys()].some(id => fix.has(id));

  return (
    <>
      <Panel title="三阶段验证" accentBar>
        <ol className="divide-y divide-border">
          {stages.map(([name, stage], index) => (
            <li key={name} className="py-3 first:pt-0 last:pb-0">
              <div className="flex items-center gap-3">
                <span className="font-mono text-xs text-ink-muted">0{index + 1}</span>
                <h3 className="flex-1 text-[13px] font-medium">{name}</h3>
                <span className={"text-xs " + stageColors[stage.status]}>{stageLabels[stage.status]}</span>
              </div>
              {stage.detail && (
                <p className="mt-1 whitespace-pre-wrap pl-6 text-xs leading-relaxed text-ink-secondary">
                  {stage.detail}
                </p>
              )}
              {index === 0 && stage.assertions.map((a) => (
                <p className="mt-1 pl-6 text-xs" key={a.assertion_id}>
                  {a.assertion_id} · {a.passed ? "通过" : "失败"}
                  {a.expected != null && " · 预期 " + a.expected}
                  {a.observed != null && " · 实际 " + a.observed}
                </p>
              ))}
            </li>
          ))}
        </ol>
      </Panel>
      {result.fix_verification.supplements?.map(s => (
        <Panel key={s.source.sha256} title={"运行后补充检查 · 第 " + s.version + " 版"}>
          <p className="text-sm text-amber-200">{s.reason}</p>
          <p className="mt-2 break-all font-mono text-xs">SHA-256 · {s.source.sha256}</p>
        </Panel>
      ))}
      <Panel title={layered ? "独立验证证据" : "基线与修复断言对照"} noPadding>
        {ids.length ? (
          <table className="w-full table-fixed wrap-anywhere text-left text-xs leading-relaxed">
            <thead className="bg-black/15 text-ink-secondary">
              <tr>{(layered ? ["检查项", "验证结果"] : ["断言", "原始基线", "修复后"]).map((h, i) =>
                <th key={h} className={"p-3 font-medium" + (layered && !i ? " w-[28%]" : "")}>{h}</th>)}</tr>
            </thead>
            <tbody className="divide-y divide-border">
              {ids.map((id) => (
                <tr key={id}>
                  <th scope="row" className="p-3 align-top font-mono font-normal">
                    {fix.get(id)?.layer && <p className="text-ink-muted">
                      {fix.get(id)?.layer === "system" ? "系统检查" : "业务验收"}</p>}
                    {fix.get(id)?.layer === "system" && <p>{systemChecks[id]}</p>}
                    {layered && baseline.has(id) && <p>原始基线</p>}
                    <span className={layered ? "text-[11px] text-ink-secondary" : ""}>{id}</span>
                  </th>
                  {layered ? <AssertionCell item={fix.get(id) ?? baseline.get(id)} baseline={baseline.has(id)} /> :
                    <><AssertionCell item={baseline.get(id)} baseline /><AssertionCell item={fix.get(id)} /></>}
                </tr>
              ))}
            </tbody>
          </table>
        ) : <p className="p-4 text-xs text-ink-secondary">本次验证没有返回断言结果。</p>}
      </Panel>
      {stages.some(([, stage]) => stage.artifacts.length || stage.assertions.some((a) => a.evidence)) && (
        <Panel title="验证证据">
          <div className="divide-y divide-border">
            {stages.map(([name, stage]) => (
              <div key={name} className="empty:hidden py-2">
                <FileList taskId={taskId} files={stage.artifacts} name={name + "证据"} />
                {stage.assertions.map((a) => a.evidence && (
                  <ReportFile key={a.assertion_id} taskId={taskId}
                    file={a.evidence} name={name + " · " + a.assertion_id} />
                ))}
              </div>
            ))}
          </div>
        </Panel>
      )}
    </>
  );
}
