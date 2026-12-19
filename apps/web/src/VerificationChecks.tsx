import type { Schema } from "./api/contracts";
import { Check, CircleAlert, Minus, X } from "lucide-react";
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

const ruleMode = { exploratory: "运行后补充检查", explicit: "明确答案", reference: "独立计算" };

export function AssertionCell({ item, baseline }: { item?: Assertion; baseline?: boolean }) {
  if (!item) return <td className="p-3 text-ink-muted">无此项</td>;
  return (
    <td className="space-y-1 p-3 align-top">
      <p className={item.passed ? "text-emerald-300" : "text-rose-300"}>
        {baseline ? (item.passed ? "观察到故障" : "未满足故障断言") : item.passed ? "通过" : "失败"}
      </p>
      <Measurements item={item} />
    </td>
  );
}

type StageStatus = Schema["VerificationStageStatus"];

const marks = {
  PASSED: { Icon: Check, color: "bg-emerald-400/10 text-emerald-300" },
  FAILED: { Icon: X, color: "bg-rose-400/10 text-rose-300" },
  INCONCLUSIVE: { Icon: CircleAlert, color: "bg-amber-400/10 text-amber-300" },
  NOT_RUN: { Icon: Minus, color: "bg-slate-400/10 text-ink-secondary" },
};

export function CheckMark({ status }: { status: StageStatus }) {
  const { Icon, color } = marks[status];
  return <span aria-hidden="true" className={"inline-grid size-[19px] shrink-0 place-items-center rounded-full " + color}>
    <Icon className="size-3.5" strokeWidth={2.5} />
  </span>;
}

function Measurements({ item, baseline }: { item: Assertion; baseline?: boolean }) {
  return <div className="space-y-1">
    <div className="flex flex-wrap gap-x-4 gap-y-1 text-ink-secondary">
      {baseline && <span>原始基线 · {item.passed ? "观察到故障" : "未满足故障断言"}</span>}
      {item.expected != null && <span className="whitespace-pre-wrap">预期 <span className="text-ink">{item.expected}</span></span>}
      {item.observed != null && <span className="whitespace-pre-wrap">实际 <span className={
        item.passed ? "text-emerald-300" : "text-rose-300"}>{item.observed}</span></span>}
    </div>
    {item.rule && <div className="space-y-0.5 text-ink-secondary">
      <p className="text-indigo-200">{ruleMode[item.rule.mode]}</p>
      <p>输入 · {item.rule.input}</p><p>依据 · {item.rule.basis}</p>
    </div>}
  </div>;
}

function Checks({ items, baseline = [], title }: { items: Assertion[]; baseline?: Assertion[]; title: string }) {
  const before = new Map(baseline.map(item => [item.assertion_id, item]));
  const after = new Map(items.map(item => [item.assertion_id, item]));
  const ids = [...new Set([...after.keys(), ...before.keys()])];
  const paired = items.length > 0 && baseline.length > 0;
  return <table aria-label={title} className="w-full table-fixed text-left text-xs leading-relaxed">
    <tbody className="divide-y divide-border">
      {ids.map(id => {
        const original = before.get(id);
        const check = after.get(id);
        const item = check ?? original!;
        const system = check?.layer === "system";
        const hasValues = item.observed != null || item.expected != null;
        return <tr key={id}>
          <th scope="row" className="w-[40%] py-2.5 pr-2 align-top font-medium">
            <div className="flex items-start gap-2">
              <CheckMark status={item.passed ? "PASSED" : "FAILED"} />
              <div className="min-w-0">
                {check?.layer && <span className="block text-[11px] text-ink-secondary">
                  {system ? "系统检查" : "业务验收"}</span>}
                {system && Object.hasOwn(systemChecks, id) ? <>{systemChecks[id]}<span className="block text-[11px] text-ink-muted">{id}</span></> : id}
                {check && hasValues && <span className={item.passed ? "sr-only" : "ml-1 text-rose-300"}>{item.passed ? "通过" : "失败"}</span>}
              </div>
            </div>
          </th>
          <td className="space-y-1.5 py-2.5 align-top">
            {check && !hasValues && <span className={item.passed ? "text-emerald-300" : "text-rose-300"}>
              {item.passed ? "通过" : "失败"}
            </span>}
            {check ? <Measurements item={check} /> : paired && <p>修复后 · <span>无此项</span></p>}
            {original && <div className={paired ? "text-[11px]" : ""}><Measurements item={original} baseline /></div>}
            {paired && !original && <p className="text-[11px] text-ink-muted">原始基线 · <span>无此项</span></p>}
          </td>
        </tr>;
      })}
    </tbody>
  </table>;
}

// Older and current reports both store these runner defaults as free text.
const runnerMessages = new Map([
  ["All approved assertions passed.", "已确认的断言全部通过。"],
  ["An approved acceptance or regression assertion failed.", "有验收或回归断言未通过。"],
  ["Original failure matched and the baseline snapshot was frozen.", "已复现原故障并冻结基线快照。"],
  ["The approved original failure was not reproduced.", "未复现已确认的原故障。"],
  ["Baseline verification timed out.", "基线验证超时。"],
  ["Applies only to the approved environment, reproduction inputs and frozen assertions.", "结论仅适用于已确认的环境、复现输入和冻结断言。"],
  ["Other environments and behavior outside the approved assertions were not verified.", "其他环境以及断言范围外的行为尚未验证。"],
]);

function stageDetail(detail?: string | null) {
  if (!detail) return null;
  return runnerMessages.get(detail) ?? detail.replace(
    /^Prepared baseline and checked the frozen Oracle in (\d+) ms\.$/,
    (_, ms) => `已准备基线并检查冻结判据，用时 ${Number(ms) / 1000} 秒。`,
  );
}

function Condition({ line }: { line: string }) {
  if (/^Oracle: .+ \([a-f0-9]{64}\)$/.test(line)) {
    return <details><summary className="hover:text-ink">验证判据标识与摘要</summary>
      <p className="break-all font-mono">{line}</p>
    </details>;
  }
  return <p className="whitespace-pre-wrap">{line.replace(/^Image: /, "镜像 · ").replace(/^Dependencies: /, "基线依赖 · ")}</p>;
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
  const setup = result.environment_setup.assertions;
  const baseline = result.baseline_reproduction.assertions;
  const fix = result.fix_verification.assertions;
  const system = fix.filter(item => item.layer === "system");
  const business = fix.filter(item => item.layer !== "system");
  const fixIds = new Set(fix.map(item => item.assertion_id));
  const paired = baseline.some(item => fixIds.has(item.assertion_id));
  const hasEvidence = stages.some(([, stage]) => stage.artifacts.length || stage.assertions.some(a => a.evidence));
  const notes = stages.filter(([, stage]) => stage.status !== "PASSED" && stage.detail);
  const passed = stages.filter(([, stage]) => stage.status === "PASSED" && stage.detail);

  return <div className="space-y-3 text-xs leading-relaxed">
    <ol aria-label="三阶段验证" className="flex flex-col gap-2 rounded-lg bg-elevated px-3 py-2.5 @min-[540px]/report:flex-row @min-[540px]/report:flex-wrap @min-[540px]/report:items-center">
      {stages.map(([name, stage], index) => (
        <li key={name} className="flex items-center gap-1.5">
          {index > 0 && <span className="mr-1 hidden h-px w-8 bg-border-strong @min-[540px]/report:block @min-[690px]/report:w-14" />}
          <CheckMark status={stage.status} />
          <span>{index === 1 && stage.status === "PASSED" ? "已复现原故障" : name + stageLabels[stage.status]}</span>
        </li>
      ))}
    </ol>
    {notes.map(([name, stage]) => <p key={name} className={"whitespace-pre-wrap rounded-md border-l-2 px-3 py-2 " +
      (stage.status === "FAILED" ? "border-rose-400 bg-rose-500/5 text-rose-200" : "border-amber-400 bg-amber-500/5 text-amber-200")}>
      {name} · {stageDetail(stage.detail)}
    </p>)}
    {!!setup.length && <div>
      <h4 className="font-medium">环境准备检查</h4>
      <Checks items={setup} title="环境准备检查" />
    </div>}
    {paired ? <Checks items={fix} baseline={baseline} title="基线与修复断言对照" /> : <>
      {!!business.length && <Checks items={business} title="独立验证证据" />}
      {!!system.length && <details open={system.some(item => !item.passed)}>
        <summary className="text-ink-secondary hover:text-ink">
          系统检查 · {system.filter(item => item.passed).length}/{system.length} 通过
        </summary>
        <Checks items={system} title="系统检查" />
      </details>}
      {!!baseline.length && <details open={!fix.length || result.baseline_reproduction.status !== "PASSED"}>
        <summary className="text-ink-secondary hover:text-ink">原始基线 · {baseline.length} 项断言</summary>
        <Checks items={[]} baseline={baseline} title="原始基线" />
      </details>}
    </>}
    {!setup.length && !baseline.length && !fix.length && <p className="text-ink-secondary">本次验证没有返回断言结果。</p>}
    {result.fix_verification.supplements?.map(s => (
      <details key={s.source.sha256} className="space-y-1 text-ink-secondary">
        <summary className="text-amber-200">运行后补充检查 · 第 {s.version} 版</summary>
        <p>{s.reason}</p>
        <p className="break-all font-mono">SHA-256 · {s.source.sha256}</p>
      </details>
    ))}
    {!!result.unverified_boundaries.length && <div className={"space-y-1 rounded-md border-l-2 px-3 py-2.5 " +
      (result.verdict === "INCONCLUSIVE" ? "border-amber-400 bg-amber-400/5 text-amber-200"
        : "border-slate-400 bg-slate-400/5 text-ink-secondary")}>
      {result.unverified_boundaries.map((line, i) => <p key={i} className="whitespace-pre-wrap">
        {i === 0 && <span className="mr-3 font-medium">未验证范围</span>}{runnerMessages.get(line) ?? line}
      </p>)}
    </div>}
    <div className="flex gap-3 text-ink-secondary">
      <h4 className="shrink-0 font-medium">适用条件</h4>
      <div className="space-y-1">{result.conditions.length
        ? result.conditions.map((line, i) => <Condition key={i} line={line} />) : "未提供"}</div>
    </div>
    {!!passed.length && <details className="space-y-1.5 text-ink-secondary">
      <summary className="hover:text-ink">已通过阶段的记录</summary>
      {passed.map(([name, stage]) => <p key={name} className="whitespace-pre-wrap">{name} · {stageDetail(stage.detail)}</p>)}
    </details>}
    {hasEvidence && <details className="border-t border-border pt-3">
      <summary className="text-ink-secondary hover:text-ink">验证证据</summary>
      <div className="mt-2 divide-y divide-border">
        {stages.map(([name, stage]) => (
          <div key={name} className="py-2 empty:hidden">
            <FileList taskId={taskId} files={stage.artifacts} name={name + "证据"} />
            {stage.assertions.map((a) => a.evidence && (
              <ReportFile key={a.assertion_id} taskId={taskId}
                file={a.evidence} name={name + " · " + a.assertion_id} />
            ))}
          </div>
        ))}
      </div>
    </details>}
  </div>;
}
