import { useState } from "react";
import {
  ArrowRight,
  Check,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  PanelRightClose,
  Pencil,
  SlidersHorizontal,
  Target,
  X,
} from "lucide-react";
import { Link } from "react-router-dom";
import type { Schema } from "./api/contracts";
import {
  Button,
  EmptyState,
  ErrorNotice,
  FactLevelTag,
  Skeleton,
  VersionTag,
} from "./components";

function levelDotColor(level: Schema["FactLevel"]) {
  if (level === "confirmed") return "bg-emerald-400";
  if (level === "inferred") return "bg-indigo-400";
  return "bg-slate-500";
}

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
        <p className="truncate font-mono text-[10px] text-[#667085]" title={fact.source_refs.join("、")}>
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
  onEditGoal?: (update: Omit<Schema["GoalUpdateRequest"], "expected_revision">) => Promise<void>;
  onClose: () => void;
}) {
  const [budgetOpen, setBudgetOpen] = useState(false);
  const [editing, setEditing] = useState(false);
  const [editGoal, setEditGoal] = useState("");
  const [editObserved, setEditObserved] = useState("");
  const [editExpected, setEditExpected] = useState("");
  const [saving, setSaving] = useState(false);
  const [editError, setEditError] = useState("");

  const canEdit =
    Boolean(onEditGoal) &&
    Boolean(card) &&
    !frozen &&
    Boolean(task) &&
    (task!.status === "CREATED" || task!.waiting_reason === "confirm_goal");

  const startEdit = () => {
    if (!card) return;
    setEditGoal(card.goal.value ?? "");
    setEditObserved(card.observed_behavior.value ?? "");
    setEditExpected(card.expected_behavior.value ?? "");
    setEditError("");
    setEditing(true);
  };

  const handleSave = async () => {
    if (!onEditGoal || !card) return;
    setSaving(true);
    setEditError("");
    try {
      await onEditGoal({
        goal: editGoal.trim() || null,
        observed_behavior: editObserved.trim() || null,
        expected_behavior: editExpected.trim() || null,
      });
      setEditing(false);
    } catch (err) {
      setEditError(err instanceof Error ? err.message : "保存失败");
    } finally {
      setSaving(false);
    }
  };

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
          {canEdit && !editing && (
            <button
              type="button"
              onClick={startEdit}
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

        {card && editing && (
          <div className="space-y-3">
            <div className="rounded-xl border border-indigo-400/30 bg-[#121622] p-3.5 space-y-3">
              <div className="flex items-center justify-between">
                <span className="text-xs font-semibold text-indigo-200">
                  微调目标草稿
                </span>
                <button
                  type="button"
                  onClick={() => setEditing(false)}
                  aria-label="取消编辑"
                  className="text-[#7C859B] hover:text-[#F3F4F6]"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              </div>
              <label className="block space-y-1 text-xs">
                <span className="text-[#8B94A8]">目标</span>
                <textarea
                  rows={2}
                  value={editGoal}
                  onChange={(e) => setEditGoal(e.target.value)}
                  className="w-full rounded-lg border border-[#262E42] bg-[#0C1018] p-2.5 text-xs text-[#F3F4F6] focus:border-indigo-400 focus:outline-none"
                />
              </label>
              <label className="block space-y-1 text-xs">
                <span className="text-[#8B94A8]">问题现象</span>
                <textarea
                  rows={3}
                  value={editObserved}
                  onChange={(e) => setEditObserved(e.target.value)}
                  className="w-full rounded-lg border border-[#262E42] bg-[#0C1018] p-2.5 text-xs text-[#F3F4F6] focus:border-indigo-400 focus:outline-none"
                />
              </label>
              <label className="block space-y-1 text-xs">
                <span className="text-[#8B94A8]">预期行为</span>
                <textarea
                  rows={3}
                  value={editExpected}
                  onChange={(e) => setEditExpected(e.target.value)}
                  className="w-full rounded-lg border border-[#262E42] bg-[#0C1018] p-2.5 text-xs text-[#F3F4F6] focus:border-indigo-400 focus:outline-none"
                />
              </label>
              {editError && <ErrorNotice message={editError} />}
              <div className="flex justify-end gap-2 pt-1">
                <Button
                  size="sm"
                  variant="ghost"
                  disabled={saving}
                  onClick={() => setEditing(false)}
                >
                  取消
                </Button>
                <Button
                  size="sm"
                  variant="primary"
                  disabled={saving}
                  onClick={() => void handleSave()}
                >
                  <Check className="h-3.5 w-3.5" aria-hidden="true" />
                  {saving ? "保存中…" : "保存草稿"}
                </Button>
              </div>
            </div>
          </div>
        )}

        {card && !editing && (
          <div className="space-y-4">
            {/* Grouped Core Definition Card */}
            <section className="divide-y divide-[#1C2230] rounded-xl border border-[#1E2535] bg-[#11151E] px-3.5 py-3">
              <CoreFactRow label="目标" fact={card.goal} />
              <CoreFactRow label="问题现象" fact={card.observed_behavior} />
              <CoreFactRow label="预期行为" fact={card.expected_behavior} />
            </section>

            {/* Environment Chips */}
            {card.environment.length > 0 && (
              <section className="space-y-2">
                <h3 className="text-[11px] font-medium tracking-wide text-[#8B94A8]">
                  运行环境
                </h3>
                <div className="flex flex-wrap gap-1.5">
                  {card.environment.map((fact, index) => (
                    <span
                      key={`env-${index}`}
                      title={`事实等级：${fact.level}${fact.source_refs.length ? ` · 来源：${fact.source_refs.join("、")}` : ""}`}
                      className="inline-flex items-center gap-1.5 rounded-lg border border-[#22293A] bg-[#121622] px-2.5 py-1 text-xs text-[#D4DCEB]"
                    >
                      <span
                        className={`h-1.5 w-1.5 shrink-0 rounded-full ${levelDotColor(fact.level)}`}
                      />
                      <span className="text-[#8B94A8]">{fact.name}:</span>
                      <span className="font-mono text-[11px] text-[#F3F4F6]">
                        {fact.value ?? "待澄清"}
                      </span>
                    </span>
                  ))}
                </div>
              </section>
            )}

            {/* Reproduction Steps */}
            {card.reproduction_steps.length > 0 && (
              <section className="space-y-2">
                <h3 className="text-[11px] font-medium tracking-wide text-[#8B94A8]">
                  复现步骤
                </h3>
                <ol className="space-y-1.5 rounded-xl border border-[#1E2535] bg-[#11151E] p-3 text-xs text-[#D4DCEB]">
                  {card.reproduction_steps.map((fact, index) => (
                    <li
                      key={`step-${index}`}
                      className="flex items-start justify-between gap-2"
                    >
                      <div className="flex min-w-0 items-start gap-2">
                        <span className="mt-0.5 font-mono text-[10px] text-[#6E778D] tabular-nums">
                          {index + 1}.
                        </span>
                        <span className="break-words leading-relaxed">
                          {fact.value ?? "待澄清"}
                        </span>
                      </div>
                      <span
                        className={`mt-1.5 h-1.5 w-1.5 shrink-0 rounded-full ${levelDotColor(fact.level)}`}
                        title={fact.level}
                      />
                    </li>
                  ))}
                </ol>
              </section>
            )}

            {/* Acceptance Criteria */}
            {card.acceptance_criteria.length > 0 && (
              <section className="space-y-2">
                <h3 className="text-[11px] font-medium tracking-wide text-[#8B94A8]">
                  验收条件
                </h3>
                <ul className="space-y-1.5 rounded-xl border border-[#1E2535] bg-[#11151E] p-3 text-xs text-[#D4DCEB]">
                  {card.acceptance_criteria.map((fact, index) => (
                    <li
                      key={`accept-${index}`}
                      className="flex items-start gap-2"
                    >
                      <CheckCircle2
                        className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-400/80"
                        aria-hidden="true"
                      />
                      <span className="min-w-0 flex-1 break-words leading-relaxed">
                        {fact.value ?? "待澄清"}
                      </span>
                    </li>
                  ))}
                </ul>
              </section>
            )}

            {/* Constraints */}
            {card.constraints.length > 0 && (
              <section className="space-y-2">
                <h3 className="text-[11px] font-medium tracking-wide text-[#8B94A8]">
                  约束条件
                </h3>
                <ul className="space-y-1 rounded-xl border border-[#1E2535] bg-[#11151E] p-3 text-xs text-[#CBD5E1]">
                  {card.constraints.map((fact, index) => (
                    <li key={`constraint-${index}`} className="flex items-start gap-2">
                      <span className="mt-1.5 h-1 w-1 shrink-0 rounded-full bg-[#6E778D]" />
                      <span className="break-words leading-relaxed">
                        {fact.value ?? "待澄清"}
                      </span>
                    </li>
                  ))}
                </ul>
              </section>
            )}

            {/* Collapsible Research Mode & Budget */}
            <section className="overflow-hidden rounded-xl border border-[#1E2535] bg-[#11151E]">
              <button
                type="button"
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
                    {Math.round(card.budget.max_execution_ms / 1000)}s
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
                  {card.specified_solution && (
                    <p className="mb-2 text-[#CBD5E1]">
                      指定方案：{card.specified_solution}
                    </p>
                  )}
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
                      {card.budget.max_execution_ms / 1000} 秒
                    </dd>
                    <dt className="text-[#7C859B]">沙箱 TTL</dt>
                    <dd className="text-right font-mono text-[#D4DCEB]">
                      {card.budget.sandbox_ttl_ms / 1000} 秒
                    </dd>
                    <dt className="text-[#7C859B]">费用上限</dt>
                    <dd className="text-right font-mono text-[#D4DCEB]">
                      {card.budget.max_cost_usd_micros == null
                        ? "未设置"
                        : `$${card.budget.max_cost_usd_micros / 1000000}`}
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
        {frozen ? (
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
