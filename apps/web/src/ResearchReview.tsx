import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useNavigate } from "react-router-dom";
import { ArrowRight, BookOpen, ShieldCheck } from "lucide-react";
import { api, ApiRequestError } from "./api/client";
import type { Schema } from "./api/contracts";
import { taskPath } from "./api/task-navigation";
import {
  Button,
  EmptyState,
  ErrorNotice,
  Panel,
  Skeleton,
  VersionTag,
} from "./components";

export function ResearchReview({ taskId }: { taskId: string }) {
  const task = useQuery({
    queryKey: ["task", taskId],
    queryFn: () => api.task(taskId),
    retry: false,
    refetchInterval: (query) =>
      query.state.data?.status === "RESEARCHING" ? 3000 : false,
  });
  const plan = useQuery({
    queryKey: ["plan", taskId],
    retry: false,
    queryFn: async () => {
      try {
        return await api.plan(taskId);
      } catch (error) {
        if (error instanceof ApiRequestError && error.status === 404)
          return null;
        throw error;
      }
    },
    refetchInterval: task.data?.status === "RESEARCHING" ? 3000 : false,
  });
  const goal = useQuery({
    queryKey: ["goal", taskId],
    queryFn: () => api.goal(taskId),
    retry: false,
  });
  if (task.isPending || plan.isPending || goal.isPending) return <Skeleton />;
  if (task.isError)
    return (
      <ErrorNotice
        message={task.error.message}
        retry={() => void task.refetch()}
      />
    );
  if (plan.isError)
    return (
      <ErrorNotice
        message={plan.error.message}
        retry={() => void plan.refetch()}
      />
    );
  if (goal.isError)
    return (
      <ErrorNotice
        message={goal.error.message}
        retry={() => void goal.refetch()}
      />
    );
  if (!plan.data)
    return (
      <EmptyState
        title={
          task.data.status === "RESEARCHING"
            ? "研究进行中，等待可审阅方案"
            : "暂无可审阅方案（Not found）"
        }
      >
        {task.data.status === "RESEARCHING"
          ? "页面会自动检查研究结果。"
          : "后端尚未提供可审阅方案，不能冻结资料包或启动实验。"}
        <Button
          className="mt-3"
          onClick={() => {
            void task.refetch();
            void plan.refetch();
          }}
        >
          刷新研究结果
        </Button>
      </EmptyState>
    );
  return (
    <ReviewSheet
      task={task.data}
      draft={plan.data}
      goal={goal.data}
      refreshing={plan.isFetching || task.isFetching || goal.isFetching}
    />
  );
}

function ReviewSheet({
  task,
  draft,
  goal,
  refreshing,
}: {
  task: Schema["TaskDetail"];
  draft: Schema["PlanDraft"];
  goal: Schema["GoalCardVersion"];
  refreshing: boolean;
}) {
  const key = JSON.stringify(draft.reference);
  const [selection, setSelection] = useState({ key, ids: [] as string[] });
  const selected = selection.key === key ? selection.ids : [];
  function setSelected(value: string[] | ((ids: string[]) => string[])) {
    setSelection({
      key,
      ids: typeof value === "function" ? value(selected) : value,
    });
  }
  const [highlighted, setHighlighted] = useState<string | null>(null);
  const client = useQueryClient();
  const navigate = useNavigate();
  const editable =
    task.status === "WAITING_USER" && task.waiting_reason === "confirm_package";
  const sameGoal =
    goal.goal_id === draft.goal_version.object_id &&
    goal.version === draft.goal_version.version &&
    goal.content_hash === draft.goal_version.content_hash;
  const confirm = useMutation({
    retry: false,
    mutationFn: (body: Schema["PlanConfirmationRequest"]) =>
      api.confirmPlan(task.id, body),
    onSuccess: async (result) => {
      client.setQueryData(["task", task.id], result.task);
      await Promise.all(
        ["tasks", "dashboard"].map((key) =>
          client.invalidateQueries({ queryKey: [key] }),
        ),
      );
      navigate(taskPath(result.task));
    },
    onError: async () => {
      setSelected([]);
      await Promise.all(
        ["task", "plan", "goal"].map((key) =>
          client.invalidateQueries({ queryKey: [key, task.id] }),
        ),
      );
    },
  });
  const busy = confirm.isPending;
  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-[#22293A] bg-[#11151E] p-3 text-xs text-[#A1A9BC]">
        <span>
          研究模式：
          {sameGoal
            ? goal.research_mode === "specified"
              ? "验证指定方案"
              : "自动研究"
            : "目标版本已变化，请重新加载并审阅"}
        </span>
        <span>勾选要执行的方案；点击来源标签可定位外部证据。</span>
      </div>
      {sameGoal && goal.specified_solution && (
        <p className="break-words text-sm text-[#A1A9BC]">
          指定方案：{goal.specified_solution}
        </p>
      )}
      {!editable && (
        <div className="text-sm text-[#A1A9BC]">
          {task.package_version ? (
            <>
              资料包 v{task.package_version.version}{" "}
              已冻结。以下展示研究草稿，已执行的选择以冻结资料包为准。
              <Link
                className="ml-2 text-indigo-300 underline"
                to={`/tasks/${encodeURIComponent(task.id)}/execution`}
              >
                查看执行阶段
              </Link>
            </>
          ) : (
            "当前任务不处于方案确认阶段，方案只读。"
          )}
        </div>
      )}
      {draft.candidates.length === 0 && (
        <EmptyState title="未找到可用方案（Not found）">
          需要补充问题材料或研究结果，当前不能开始实验。
        </EmptyState>
      )}
      <div className="grid grid-cols-1 items-start gap-5 xl:grid-cols-[0.85fr_1.15fr_0.95fr]">
        <Panel
          title="证据来源"
          subtitle="外部资料摘录 · 尚待实验验证"
          icon={<BookOpen className="h-4 w-4" />}
        >
          <div className="space-y-3">
            {draft.source_evidence.length === 0 && (
              <EmptyState title="暂无外部证据">
                查看候选方案中的 Agent 推导依据。
              </EmptyState>
            )}
            {draft.source_evidence.map((source) => (
              <article
                id={`source-${source.evidence_id}`}
                key={source.evidence_id}
                className={`scroll-mt-4 break-words rounded-xl border p-3 ${highlighted === source.evidence_id ? "border-indigo-400 bg-indigo-500/10" : "border-[#202737] bg-[#151A25]"}`}
              >
                <p className="text-xs font-semibold text-indigo-300">
                  外部出处 · {source.locator ?? source.evidence_id}
                </p>
                <a
                  className="mt-2 block break-all text-xs text-[#A1A9BC] underline"
                  href={
                    /^https?:\/\//i.test(source.source_url)
                      ? source.source_url
                      : undefined
                  }
                  target="_blank"
                  rel="noreferrer"
                >
                  {source.source_url}
                </a>
                <p className="mt-2 whitespace-pre-wrap text-sm text-[#D4DCEB]">
                  {source.excerpt}
                </p>
                <time
                  dateTime={source.retrieved_at}
                  className="mt-2 block text-[11px] text-[#8B94A8]"
                >
                  检索于 {new Date(source.retrieved_at).toLocaleString()}
                </time>
              </article>
            ))}
          </div>
        </Panel>
        <Panel
          title="候选方案"
          subtitle="可多选；均非已验证结论"
          accentBar
          headerRight={<VersionTag version={draft.reference.version} />}
        >
          <fieldset
            disabled={!editable || busy || refreshing || !sameGoal}
            className="min-w-0 space-y-3"
          >
            <legend className="sr-only">选择待执行的候选方案</legend>
            {draft.candidates.map((candidate) => (
              <article
                key={candidate.candidate_id}
                className={`min-w-0 rounded-xl border p-4 ${selected.includes(candidate.candidate_id) ? "border-indigo-400/60 bg-indigo-500/10" : "border-[#202737] bg-[#151A25]"}`}
              >
                <label className="flex cursor-pointer items-start gap-3 text-sm font-semibold text-[#F3F4F6]">
                  <input
                    type="checkbox"
                    className="mt-1 h-4 w-4 shrink-0 accent-indigo-500"
                    checked={selected.includes(candidate.candidate_id)}
                    onChange={(event) =>
                      setSelected((ids) =>
                        event.target.checked
                          ? [...ids, candidate.candidate_id]
                          : ids.filter((id) => id !== candidate.candidate_id),
                      )
                    }
                  />
                  {candidate.title}
                </label>
                <div className="mt-3 flex flex-wrap gap-2 text-xs text-indigo-300">
                  {candidate.evidence_ids.length > 0 && (
                    <span className="rounded border border-indigo-400/25 px-2 py-1">
                      外部出处提炼
                    </span>
                  )}
                  {candidate.derivation && (
                    <span className="rounded border border-amber-400/25 px-2 py-1 text-amber-200">
                      Agent 推导
                    </span>
                  )}
                </div>
                {candidate.derivation && (
                  <p className="mt-2 whitespace-pre-wrap break-words text-xs text-[#A1A9BC]">
                    推导依据：{candidate.derivation}
                  </p>
                )}
                {candidate.prerequisites.length > 0 && (
                  <p className="mt-2 break-words text-xs text-[#A1A9BC]">
                    前提：{candidate.prerequisites.join("；")}
                  </p>
                )}
                <pre className="mt-3 overflow-x-auto rounded-lg border border-[#1E2536] bg-[#0B0E15] p-3 text-xs text-indigo-200">
                  {candidate.steps.join("\n")}
                </pre>
                <div className="mt-3 flex flex-wrap gap-2">
                  {candidate.evidence_ids.map((id) => {
                    const source = draft.source_evidence.find(
                      (item) => item.evidence_id === id,
                    );
                    return (
                      <a
                        key={id}
                        href={`#source-${id}`}
                        onClick={() => setHighlighted(id)}
                        className="break-all rounded border border-[#283249] px-2 py-1 text-xs text-indigo-300 underline"
                      >
                        {source?.locator ?? id}
                      </a>
                    );
                  })}
                </div>
              </article>
            ))}
          </fieldset>
        </Panel>
        <Panel
          title="执行前审阅"
          subtitle="确认后冻结资料包与验证判据"
          accentBar
          icon={<ShieldCheck className="h-4 w-4" />}
          headerRight={
            task.package_version && (
              <VersionTag
                version={task.package_version.version}
                frozen
                prefix="Pkg v"
              />
            )
          }
          footer={
            <div className="space-y-3">
              <p className="text-xs text-[#A1A9BC]">
                已选择 {selected.length} 项方案
              </p>
              <Button
                variant="primary"
                className="w-full"
                disabled={
                  !editable ||
                  selected.length === 0 ||
                  busy ||
                  refreshing ||
                  !sameGoal
                }
                onClick={() =>
                  confirm.mutate({
                    reviewed: draft.reference,
                    expected_revision: task.revision,
                    selected_candidate_ids: draft.candidates
                      .filter((candidate) =>
                        selected.includes(candidate.candidate_id),
                      )
                      .map((candidate) => candidate.candidate_id),
                  })
                }
              >
                {busy ? "正在确认…" : "确认资料包并开始实验"}
                <ArrowRight className="h-4 w-4" />
              </Button>
              {confirm.isError && (
                <ErrorNotice
                  message={
                    confirm.error instanceof ApiRequestError &&
                    confirm.error.status === 409
                      ? "方案或任务状态已变化，已重新读取。请重新审阅并勾选方案。"
                      : confirm.error.message
                  }
                />
              )}
            </div>
          }
        >
          <div className="space-y-4 break-words text-xs text-[#D4DCEB]">
            <section>
              <h3 className="font-semibold text-[#F3F4F6]">问题与复现步骤</h3>
              <p className="mt-2">实际：{draft.observed_behavior}</p>
              <p className="mt-1">预期：{draft.expected_behavior}</p>
              <ol className="mt-2 list-inside list-decimal space-y-1">
                {draft.reproduction_steps.map((step, i) => (
                  <li key={i}>{step}</li>
                ))}
              </ol>
            </section>
            {(
              [
                ["故障断言", draft.verification_oracle.failure_assertions],
                ["验收断言", draft.verification_oracle.acceptance_assertions],
                ["回归断言", draft.verification_oracle.regression_assertions],
              ] as const
            ).map(([title, assertions]) => (
              <section key={title}>
                <h3 className="font-semibold text-[#F3F4F6]">{title}</h3>
                <ul className="mt-2 list-inside list-disc space-y-1">
                  {assertions.map((assertion, i) => (
                    <li key={i}>{assertion}</li>
                  ))}
                </ul>
                {assertions.length === 0 && (
                  <p className="mt-2 text-[#8B94A8]">未提供</p>
                )}
              </section>
            ))}
            <section>
              <h3 className="font-semibold text-[#F3F4F6]">Oracle 文件</h3>
              {draft.verification_oracle.files.map((file) => (
                <div key={file.path} className="mt-2 rounded bg-[#0B0E15] p-2">
                  <p>
                    {file.path} · {file.artifact.size_bytes} 字节
                  </p>
                  <p className="mt-1 break-all text-[10px] text-[#8B94A8]">
                    SHA-256 {file.artifact.sha256}
                  </p>
                </div>
              ))}
            </section>
            <section>
              <h3 className="font-semibold text-[#F3F4F6]">环境与安全边界</h3>
              <dl className="mt-2 space-y-2">
                {[
                  ["运行镜像", draft.environment_spec.base_image],
                  ["Python", draft.environment_spec.python_version ?? "未指定"],
                  [
                    "依赖",
                    draft.environment_spec.dependencies.join("、") || "未声明",
                  ],
                  ["CPU", `${draft.environment_spec.cpu_millicores} 毫核`],
                  [
                    "内存",
                    `${draft.environment_spec.memory_bytes / 1024 / 1024} MiB`,
                  ],
                  [
                    "安装阶段网络",
                    draft.execution_scope.setup_network_hosts.join("、") ||
                      "离线",
                  ],
                  [
                    "可写路径",
                    draft.execution_scope.writable_paths.join("、") || "只读",
                  ],
                  [
                    "搜索轮次 / 迭代次数",
                    `${draft.budget.max_search_rounds} / ${draft.budget.max_iterations}`,
                  ],
                  [
                    "执行时限 / 沙箱 TTL",
                    `${draft.budget.max_execution_ms / 1000} / ${draft.budget.sandbox_ttl_ms / 1000} 秒`,
                  ],
                  ["Token 上限", draft.budget.max_tokens.toLocaleString()],
                  [
                    "费用上限",
                    draft.budget.max_cost_usd_micros == null
                      ? "未设置"
                      : `$${draft.budget.max_cost_usd_micros / 1000000}`,
                  ],
                ].map(([label, value]) => (
                  <div
                    key={label}
                    className="grid grid-cols-[auto_1fr] gap-3 border-b border-[#202737] pb-2"
                  >
                    <dt className="text-[#8B94A8]">{label}</dt>
                    <dd className="min-w-0 break-words text-right">{value}</dd>
                  </div>
                ))}
              </dl>
            </section>
          </div>
        </Panel>
      </div>
    </div>
  );
}
