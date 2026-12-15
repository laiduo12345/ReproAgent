import { useState } from "react";
import {
  ArrowRight,
  ChevronDown,
  ChevronRight,
  PanelRightClose,
  Pencil,
  SlidersHorizontal,
  Target,
} from "lucide-react";
import { Link } from "react-router-dom";
import type { Schema } from "./api/contracts";
import { formatUnits } from "./BudgetFields";
import {
  Button,
  EmptyState,
  ErrorNotice,
  FactLevelTag,
  Skeleton,
  VersionTag,
} from "./components";

function CoreFactRow({
  label,
  fact,
}: {
  label: string;
  fact: Schema["GoalFact"];
}) {
  return (
    <div className="space-y-1.5 py-3 first:pt-0 last:pb-0">
      <div className="flex items-center justify-between gap-2">
        <span className="text-[11px] font-medium tracking-wide text-[#8B94A8]">
          {label}
        </span>
        <FactLevelTag level={fact.level} />
      </div>
      <p
        className={`whitespace-pre-wrap break-words text-[13px] leading-relaxed ${
          fact.value ? "text-[#E5E7EB]" : "italic text-[#6E778D]"
        }`}
      >
        {fact.value ?? "待澄清"}
      </p>
      {fact.source_refs.length > 0 && (
        <p className="break-all font-mono text-[11px] text-ink-secondary">
          来源：{fact.source_refs.join("、")}
        </p>
      )}
    </div>
  );
}

export function GoalArtifactPanel({
  taskId,
  task,
  card,
  isPending,
  isError,
  errorMessage,
  onRetry,
  frozen,
  canConfirm,
  busy,
  onConfirm,
  onEditGoal,
  onClose,
}: {
  taskId: string;
  task?: Schema["TaskDetail"];
  card: Schema["GoalCardVersion"] | null | undefined;
  isPending: boolean;
  isError: boolean;
  errorMessage?: string;
  onRetry: () => void;
  frozen: boolean;
  canConfirm: boolean;
  busy: boolean;
  onConfirm: () => void;
  onEditGoal?: () => void;
  onClose: () => void;
}) {
  const [budgetOpen, setBudgetOpen] = useState(false);

  return (
    <aside
      aria-label="目标卡片"
      className="flex h-full min-h-0 flex-col bg-[#0D1017]"
    >
      {/* Compact Artifact Header */}
      <header className="flex h-12 shrink-0 items-center justify-between gap-2 border-b border-[#1A202D] px-4">
        <div className="flex min-w-0 items-center gap-2">
          <Target className="h-4 w-4 shrink-0 text-indigo-400" aria-hidden="true" />
          <h2 className="truncate text-[13px] font-semibold text-[#F3F4F6]">
            目标卡片
          </h2>
          {card && <VersionTag version={card.version} frozen={frozen} />}
        </div>
        <div className="flex items-center gap-1">
          {onEditGoal && (
            <button
              type="button"
              onClick={onEditGoal}
              disabled={busy}
              title="编辑目标草稿"
              className="inline-flex h-7 items-center gap-1 rounded-md px-2 text-[11px] font-medium text-[#9CA3B4] transition-colors hover:bg-[#171D2B] hover:text-[#F3F4F6]"
            >
              <Pencil className="h-3 w-3" aria-hidden="true" />
              编辑
            </button>
          )}
          <button
            type="button"
            onClick={onClose}
            aria-label="收起目标卡片"
            title="收起目标卡片"
            className="inline-flex h-7 w-7 items-center justify-center rounded-md text-[#7C859B] transition-colors hover:bg-[#171D2B] hover:text-[#F3F4F6]"
          >
            <PanelRightClose className="h-4 w-4" aria-hidden="true" />
          </button>
        </div>
      </header>

      {/* Scrollable Artifact Body */}
      <div className="flex-1 overflow-y-auto px-4 py-4">
        {isPending && <Skeleton />}
        {isError && (
          <ErrorNotice
            message={errorMessage ?? "读取目标卡片失败"}
            retry={onRetry}
          />
        )}
        {!isPending && !isError && !card && (
          <EmptyState title="等待生成目标卡片">
            在左侧描述实际报错现象与预期结果，Agent 将实时提炼结构化目标并标注事实等级。
          </EmptyState>
        )}

        {card && (
          <div className="space-y-4">
            {/* Grouped Core Definition Card */}
            <section className="divide-y divide-[#1C2230] rounded-xl border border-[#1E2535] bg-[#11151E] px-3.5 py-3">
              <CoreFactRow label="目标" fact={card.goal} />
              <CoreFactRow label="问题现象" fact={card.observed_behavior} />
              <CoreFactRow label="预期行为" fact={card.expected_behavior} />
            </section>

            {([
              ["运行环境", card.environment],
              ["复现步骤", card.reproduction_steps],
              [card.independent_acceptance ? "独立验收条件" : "验收条件", card.acceptance_criteria],
              ["约束条件", card.constraints],
            ] as const).map(([heading, facts]) => facts.length > 0 && (
              <section key={heading} className="space-y-2">
                <h3 className="text-xs font-medium text-ink-secondary">{heading}</h3>
                <div className="divide-y divide-border rounded-xl border border-border bg-surface px-3.5 py-3">
                  {facts.map((fact, index) =>
                    <CoreFactRow key={index} label={"name" in fact ? String(fact.name) : heading + " " + (index + 1)} fact={fact} />)}
                </div>
              </section>
            ))}
            {card.specified_solution && (
              <p className="whitespace-pre-wrap rounded-lg bg-hover p-3 text-xs leading-5 [overflow-wrap:anywhere]">
                指定核心方法 · {card.specified_solution}
              </p>
            )}
            <section className="overflow-hidden rounded-xl border border-[#1E2535] bg-[#11151E]">
              <button
                type="button"
                aria-expanded={budgetOpen}
                onClick={() => setBudgetOpen((v) => !v)}
                className="flex w-full items-center justify-between gap-2 px-3.5 py-2.5 text-left text-xs transition-colors hover:bg-[#151A26]"
              >
                <span className="flex min-w-0 items-center gap-2 text-[#CBD5E1]">
                  <SlidersHorizontal
                    className="h-3.5 w-3.5 shrink-0 text-[#7C859B]"
                    aria-hidden="true"
                  />
                  <span className="truncate font-medium">
                    {card.research_mode === "auto_discover"
                      ? "自动研究"
                      : "验证指定方案"}
                  </span>
                  <span className="truncate font-mono text-[11px] text-[#7C859B] tabular-nums">
                    · {card.budget.max_tokens.toLocaleString()} Token ·{" "}
                    {formatUnits(card.budget.max_execution_ms, 3)}s
                  </span>
                </span>
                {budgetOpen ? (
                  <ChevronDown className="h-3.5 w-3.5 shrink-0 text-[#7C859B]" />
                ) : (
                  <ChevronRight className="h-3.5 w-3.5 shrink-0 text-[#7C859B]" />
                )}
              </button>
              {budgetOpen && (
                <div className="border-t border-[#1C2230] px-3.5 py-3 text-xs text-[#9CA3B4]">
                  <dl className="grid grid-cols-2 gap-y-1.5 text-[11px] tabular-nums">
                    <dt className="text-[#7C859B]">搜索轮次</dt>
                    <dd className="text-right font-mono text-[#D4DCEB]">
                      {card.budget.max_search_rounds}
                    </dd>
                    <dt className="text-[#7C859B]">迭代次数</dt>
                    <dd className="text-right font-mono text-[#D4DCEB]">
                      {card.budget.max_iterations}
                    </dd>
                    <dt className="text-[#7C859B]">Token 上限</dt>
                    <dd className="text-right font-mono text-[#D4DCEB]">
                      {card.budget.max_tokens.toLocaleString()}
                    </dd>
                    <dt className="text-[#7C859B]">执行时长</dt>
                    <dd className="text-right font-mono text-[#D4DCEB]">
                      {formatUnits(card.budget.max_execution_ms, 3)} 秒
                    </dd>
                    <dt className="text-[#7C859B]">沙箱 TTL</dt>
                    <dd className="text-right font-mono text-[#D4DCEB]">
                      {formatUnits(card.budget.sandbox_ttl_ms, 3)} 秒
                    </dd>
                    <dt className="text-[#7C859B]">费用上限</dt>
                    <dd className="text-right font-mono text-[#D4DCEB]">
                      {card.budget.max_cost_usd_micros == null
                        ? "未设置"
                        : `${formatUnits(card.budget.max_cost_usd_micros, 6)} 美元`}
                    </dd>
                  </dl>
                </div>
              )}
            </section>
          </div>
        )}
      </div>

      {/* Sticky Contextual Footer */}
      <footer className="shrink-0 border-t border-[#1A202D] bg-[#0B0E15] px-4 py-3">
        {frozen && (task?.waiting_reason === "confirm_package" || task?.waiting_reason === "research_followup") &&
          <p className="mb-2 text-xs leading-5 text-ink-secondary">如需更改目标、验收或核心方法，请在研究页选择“补充研究”并创建目标新版本。</p>}
        {task?.status === "CANCELLING" || task?.status === "CANCELLED" ? (
          <p className="text-center text-xs text-ink-secondary">
            {task.status === "CANCELLING" ? "等待停止" : "任务已取消"}，目标仅供查阅。
          </p>
        ) : frozen ? (
          <Link
            to={`/tasks/${encodeURIComponent(taskId)}/research`}
            className="inline-flex h-9 w-full items-center justify-center gap-2 rounded-lg bg-[#4F46E5] px-3 text-[13px] font-medium text-white transition-colors hover:bg-[#4338CA]"
          >
            前往研究方案
            <ArrowRight className="h-4 w-4" aria-hidden="true" />
          </Link>
        ) : (
          <div className="space-y-2">
            <Button
              className="w-full"
              variant="primary"
              disabled={!canConfirm || busy}
              onClick={onConfirm}
            >
              确认目标并开始研究
              <ArrowRight className="h-4 w-4" aria-hidden="true" />
            </Button>
            {!canConfirm && (
              <p className="text-center text-[11px] text-[#6E778D]">
                在对话中补全问题现象与预期行为后即可确认
              </p>
            )}
          </div>
        )}
      </footer>
    </aside>
  );
}
