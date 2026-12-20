import { TaskResources } from "./TaskResources";
import { ExperimentDetails } from "./ExperimentDetails";
import { formatCPU, formatDuration, formatMemory, formatUSD, ruleModeLabels } from "./display";
import { FileDetails } from "./FileDetails";
import { candidateLabel } from "./run-labels";
import { useEffect, useRef, useState, type ReactNode } from "react";
import {
  ArrowRight,
  ChevronDown,
  FileCode2,
  ListChecks,
  Lock,
  Package,
  PanelRightClose,
  ShieldCheck,
  SlidersHorizontal,
  X,
} from "lucide-react";
import type { Schema } from "./api/contracts";
import { Link } from "react-router-dom";
import { Button, ErrorNotice, VersionTag } from "./components";
import type { PlanReview } from "./useResearchReview";

function Detail({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="grid grid-cols-[6.25em_minmax(0,1fr)] gap-3">
      <dt className="text-ink-secondary">{label}</dt>
      <dd className="whitespace-pre-wrap [overflow-wrap:anywhere]">{children}</dd>
    </div>
  );
}

function Disclosure({
  title,
  icon,
  children,
}: {
  title: string;
  icon: ReactNode;
  children: ReactNode;
}) {
  return (
    <details className="group mt-3">
      <summary className="flex cursor-pointer list-none items-center gap-2 rounded py-2 text-ink-secondary hover:text-ink [&::-webkit-details-marker]:hidden">
        {icon}
        {title}
        <ChevronDown className="ml-auto size-3.5 group-open:rotate-180" aria-hidden="true" />
      </summary>
      <div className="space-y-3 py-2">{children}</div>
    </details>
  );
}

import { FrozenInputs } from "./PublicInputs";

type ReviewContent = Schema["PlanDraft"] | Schema["IssuePackageVersion"];

function Verification({ draft }: { draft: ReviewContent }) {
  const oracle = draft.verification_oracle;
  const assertions = [
    ["故障", oracle.failure_assertions],
    ["验收", oracle.rules?.length ? oracle.rules.map(rule =>
      [ruleModeLabels[rule.mode], rule.input, rule.basis].join(" · ")) : oracle.acceptance_assertions],
    ["回归", oracle.regression_assertions],
  ] as const;
  return (
    <section className="py-4">
      <FrozenInputs oracle={oracle}/>
      <h3 className="mb-3 flex items-center gap-2 text-[13px] font-semibold">
        <ListChecks className="size-4 text-indigo-300" aria-hidden="true" />
        验证判据
      </h3>
      <dl className="space-y-2.5">
        {assertions.map(([label, items]) => (
          <Detail key={label} label={label}>
            {items.length ? (
              <ul className="space-y-1.5">
                {items.map((item, i) => (
                  <li key={i}>{item}</li>
                ))}
              </ul>
            ) : (
              <span className="text-ink-secondary">{label === "故障"
                ? "执行时由 Agent 根据实际输出生成断言，在新沙箱中复现通过后冻结。"
                : "未提供"}</span>
            )}
          </Detail>
        ))}
      </dl>
      <Disclosure
        title="复现步骤与验证文件"
        icon={<FileCode2 className="size-4" aria-hidden="true" />}
      >
        <ol className="ml-4 list-decimal space-y-1.5 marker:text-ink-secondary">
          {draft.reproduction_steps.map((step, i) => (
            <li key={i} className="whitespace-pre-wrap">
              {step}
            </li>
          ))}
        </ol>
        {oracle.files.map(({ path, artifact }) => (
          <div key={path} className="space-y-1 rounded-lg border border-border bg-canvas p-2.5">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <code className="wrap-anywhere text-indigo-200">{path}</code>
              <FileDetails name={path} file={artifact} />
            </div>
          </div>
        ))}
        {!oracle.files.length && <p className="text-ink-secondary">未提供验证文件</p>}
      </Disclosure>
    </section>
  );
}

function ExecutionScope({ draft }: { draft: ReviewContent }) {
  const { environment_spec: env, execution_scope: scope, budget } = draft;
  return (
    <section className="border-t border-border py-4">
      <h3 className="mb-3 flex items-center gap-2 text-[13px] font-semibold">
        <ShieldCheck className="size-4 text-indigo-300" aria-hidden="true" />
        执行边界
      </h3>
      <ExperimentDetails plan={draft} />
      <dl className="mt-3 space-y-2.5 tabular-nums">
        {!scope.experiment && <Detail label="安装网络">{scope.setup_network_hosts.join("、") || "离线"}</Detail>}
        <Detail label="可写路径">
          <code>{scope.writable_paths.join("、") || "只读"}</code>
        </Detail>
        <Detail label="执行时限">
          {formatDuration(budget.max_execution_ms)}，最多迭代 {budget.max_iterations} 次
        </Detail>
        <Detail label="Token 上限">{budget.max_tokens.toLocaleString()}</Detail>
        <Detail label="费用上限">
          {budget.max_cost_usd_micros == null
            ? "未设置"
            : formatUSD(budget.max_cost_usd_micros)}
        </Detail>
      </dl>
      <Disclosure
        title={scope.experiment ? "资源与完整预算" : "运行环境与完整预算"}
        icon={<SlidersHorizontal className="size-4" aria-hidden="true" />}
      >
        <dl className="space-y-2.5 tabular-nums">
          {!scope.experiment && <>
            <Detail label="运行镜像"><code>{env.base_image}</code></Detail>
            <Detail label="Python">{env.python_version ?? "未指定"}</Detail>
            <Detail label="依赖">{env.dependencies.join("、") || "未声明"}</Detail>
          </>}
          <Detail label="资源上限">
            {formatCPU(env.cpu_millicores)} 核 · {formatMemory(env.memory_bytes)}
            {env.disk_bytes != null && " · 磁盘 " + formatMemory(env.disk_bytes)}
          </Detail>
          <Detail label="搜索轮次">{budget.max_search_rounds} 轮</Detail>
          <Detail label="沙箱保留时长">{formatDuration(budget.sandbox_ttl_ms)}</Detail>
        </dl>
      </Disclosure>
    </section>
  );
}

function Approval({ review, draft }: { review: PlanReview; draft: Schema["PlanDraft"] }) {
  const total = draft.candidates.length;
  const [editing, setEditing] = useState(false);
  const { selected, disabled, toggle, busy, submit, message } = review;
  return (
    <footer className="max-h-[50%] shrink-0 space-y-2.5 overflow-y-auto border-t border-border-strong bg-surface px-4 py-3 text-xs">
      <TaskResources plan={draft} id={review.id} revision={review.revision} disabled={disabled}
        onEditing={setEditing} onApplied={review.appliedResources} />
      {message && <ErrorNotice message={message} />}
      <div className="flex flex-wrap items-center justify-between gap-1">
        <span aria-live="polite" className="font-medium text-indigo-200">
          已选 {selected.length} / {total} 项
        </span>
        <span className="text-ink-secondary">确认后冻结方案与判据</span>
      </div>
      {selected.length > 0 && (
        <div className="flex max-h-24 flex-wrap gap-1.5 overflow-y-auto">
          {selected.map((item) => (
            <button
              key={item.candidate_id}
              type="button"
              disabled={disabled}
              onClick={() => toggle(item.candidate_id)}
              aria-label={`移除${item.title}`}
              className="inline-flex max-w-full items-center gap-1 rounded-md border border-indigo-400/25 bg-indigo-500/10 px-2 py-1.5 text-left text-indigo-100 hover:bg-indigo-500/20"
            >
              <span className="min-w-0 [overflow-wrap:anywhere]">{item.title}</span>
              <X className="size-3.5 shrink-0" aria-hidden="true" />
            </button>
          ))}
        </div>
      )}
      {selected.length > 1 && <p className="text-ink-secondary">各方案将从同一基线分别验证。</p>}
      <Button
        className="w-full"
        variant="primary"
        disabled={editing || disabled || selected.length === 0}
        onClick={submit}
      >
        <Lock className="size-3.5" aria-hidden="true" />
        {busy ? "正在确认…" : "冻结资料包并执行"}
        <ArrowRight className="size-4" aria-hidden="true" />
      </Button>
    </footer>
  );
}

export function FrozenDetails({ record }: { record: Schema["FrozenPackage"] }) {
  const { package: pkg, run_ids } = record;
  return <section aria-label={`资料包 v${pkg.version} 确认记录`}
    className="space-y-2 pt-3 text-xs text-ink-secondary [overflow-wrap:anywhere]">
    <h3 className="font-medium text-indigo-200">目标 v{pkg.goal_version.version} · 已确认 {pkg.selected_candidate_ids.length} 项</h3>
    {pkg.selected_candidate_ids.map(id => <p key={id}>
      已选 · {candidateLabel(id, pkg.candidates, pkg.selected_candidate_ids)}
    </p>)}
    {run_ids.map((run, index) => <Link className="block text-indigo-300 underline" key={run}
      to={`/tasks/${encodeURIComponent(pkg.task_id)}/report?run=${encodeURIComponent(run)}`}>本版本第 {index + 1} 次运行 · 查看报告</Link>)}
    {!run_ids.length && <p>尚无关联运行</p>}
    <Verification draft={pkg} />
    <ExecutionScope draft={pkg} />
  </section>;
}

export function PlanArtifactPanel({
  draft,
  review,
  frozen,
  compact,
  onClose,
}: {
  draft: Schema["PlanDraft"];
  review: PlanReview;
  frozen?: Schema["FrozenPackage"];
  compact: boolean;
  onClose: () => void;
}) {
  const close = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (compact) close.current?.focus();
  }, [compact]);

  return (
    <aside
      aria-label="实验资料包"
      className={`flex min-h-0 min-w-0 shrink-0 flex-col border-border bg-sidebar ${compact ? "w-full" : "w-[clamp(338px,31cqw,410px)] border-l"}`}
    >
      <header className="flex shrink-0 items-center gap-2 border-b border-border px-4 py-3">
        <Package className="size-4 text-indigo-300" aria-hidden="true" />
        <h2 className="text-sm font-semibold">实验资料包</h2>
        <VersionTag version={frozen?.package.version ?? draft.reference.version} frozen={!!frozen} />
        <button
          type="button"
          ref={close}
          onClick={onClose}
          aria-label={compact ? "返回方案" : "收起资料包"}
          className="ml-auto inline-flex items-center gap-1 rounded-lg p-1.5 text-xs text-ink-secondary hover:bg-hover hover:text-ink"
        >
          <PanelRightClose className="size-4" aria-hidden="true" />
          {compact && "返回方案"}
        </button>
      </header>
      <div className="min-h-0 flex-1 overflow-y-auto px-4 text-xs leading-relaxed text-[#D4DCEB] [overflow-wrap:anywhere]">
        {frozen ? <FrozenDetails record={frozen} /> : <>
        {!review.editable && (
          <p className="pt-4 text-ink-secondary">
            以下为研究草稿 v{draft.reference.version} 的内容，仅供查看。
          </p>
        )}
        <Verification draft={draft} />
        <ExecutionScope draft={draft} />
        </>}
      </div>
      {review.editable && <Approval review={review} draft={draft} />}
    </aside>
  );
}
