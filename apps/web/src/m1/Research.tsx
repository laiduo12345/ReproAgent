import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { useOutletContext } from "react-router-dom";
import { api, isMock } from "../api/client";
import type { Schema } from "../api/contracts";
import { Budget, Notice, useRefresh } from "./shared";
import {
  Button,
  EmptyState,
  ErrorNotice,
  Panel,
  Skeleton,
  VersionTag,
} from "../components";

function Review({
  task,
  draft,
  mode,
}: {
  task: Schema["TaskDetail"];
  draft: Schema["PlanDraft"];
  mode: Schema["ResearchMode"];
}) {
  const refresh = useRefresh(task.id),
    [selected, setSelected] = useState<string[]>([]),
    [multiple, setMultiple] = useState(mode === "auto_discover"),
    [highlight, setHighlight] = useState("");
  const confirm = useMutation({
    mutationFn: () =>
      api.confirmPlan(task.id, {
        reviewed: draft.reference,
        expected_revision: task.revision,
        selected_candidate_ids: selected,
      }),
    onSuccess: (result) => refresh(result.task),
    onError: () => refresh(undefined, false),
  });
  const canConfirm =
    task.waiting_reason === "confirm_package" && !task.package_version;
  const choose = (id: string) =>
    setSelected((previous) =>
      multiple
        ? previous.includes(id)
          ? previous.filter((value) => value !== id)
          : [...previous, id]
        : [id],
    );
  return (
    <div className="space-y-4">
      <Notice>
        {isMock ? "Mock 方案审阅 · " : ""}研究模式：
        {mode === "specified"
          ? "指定方案验证；更改核心方法须重新确认目标"
          : "多方案自动探索"}
        。请审阅出处、冻结判据、权限和预算后选择方案。
      </Notice>
      <div className="grid min-w-0 gap-4 xl:grid-cols-3">
        <Panel title="证据来源" subtitle="外部出处与原文摘录">
          {!draft.source_evidence.length && (
            <EmptyState title="尚未找到外部来源">
              Agent 推导方案会单独显示推导依据。
            </EmptyState>
          )}
          <div className="space-y-3">
            {draft.source_evidence.map((source) => (
              <article
                key={source.evidence_id}
                id={`source-${source.evidence_id}`}
                className={`break-words rounded-lg border p-3 ${highlight === source.evidence_id ? "border-indigo-400 bg-indigo-500/10" : "border-border bg-elevated"}`}
              >
                <a
                  href={
                    /^https?:\/\//i.test(source.source_url)
                      ? source.source_url
                      : undefined
                  }
                  target="_blank"
                  rel="noreferrer"
                  className="text-sm text-indigo-300 underline"
                >
                  {source.source_url}
                </a>
                <p className="mt-2 whitespace-pre-wrap text-sm">
                  {source.excerpt}
                </p>
                <p className="mt-2 text-xs text-ink-muted">
                  定位：{source.locator ?? source.evidence_id} ·{" "}
                  {new Date(source.retrieved_at).toLocaleString("zh-CN")}
                </p>
              </article>
            ))}
          </div>
        </Panel>
        <Panel
          title="候选方案"
          headerRight={
            <VersionTag
              version={draft.reference.version}
              frozen={Boolean(task.package_version)}
            />
          }
        >
          {mode === "auto_discover" && (
            <label className="mb-4 flex items-center gap-2 text-sm">
              <input
                type="checkbox"
                checked={multiple}
                disabled={!canConfirm}
                onChange={(event) => {
                  setMultiple(event.target.checked);
                  setSelected([]);
                }}
              />
              多方案独立验证
            </label>
          )}
          <fieldset
            className="space-y-3"
            disabled={!canConfirm || confirm.isPending}
          >
            <legend className="mb-3 text-xs text-ink-secondary">
              {multiple
                ? "可勾选多个候选；每个方案从同一基线独立执行"
                : "请选择一个候选方案"}
            </legend>
            {draft.candidates.map((candidate) => (
              <article
                key={candidate.candidate_id}
                className="space-y-3 rounded-lg border border-border bg-elevated p-3"
              >
                <label className="flex items-start gap-2 text-sm font-semibold">
                  <input
                    type={multiple ? "checkbox" : "radio"}
                    name="candidate"
                    checked={selected.includes(candidate.candidate_id)}
                    onChange={() => choose(candidate.candidate_id)}
                  />
                  {candidate.title}
                </label>
                <p className="text-xs text-ink-secondary">
                  前置条件：{candidate.prerequisites.join("；") || "无额外说明"}
                </p>
                <pre className="overflow-auto rounded bg-terminal p-3 text-xs">
                  {candidate.steps.join("\n")}
                </pre>
                {candidate.evidence_ids.length > 0 && (
                  <div className="flex flex-wrap gap-2">
                    <span className="text-xs text-ink-secondary">
                      外部出处提炼：
                    </span>
                    {candidate.evidence_ids.map((id) => (
                      <button
                        type="button"
                        className="text-xs text-indigo-300 underline"
                        key={id}
                        onClick={() => {
                          setHighlight(id);
                          document
                            .getElementById(`source-${id}`)
                            ?.scrollIntoView({ block: "nearest" });
                        }}
                      >
                        {id}
                      </button>
                    ))}
                  </div>
                )}
                {candidate.derivation && (
                  <div className="rounded border border-indigo-400/30 p-2 text-xs">
                    <strong>Agent 推导依据</strong>
                    <p>{candidate.derivation}</p>
                  </div>
                )}
              </article>
            ))}
          </fieldset>
          {!draft.candidates.length && (
            <EmptyState title="未找到候选方案">
              补充输入或等待研究结果，不能提交空方案。
            </EmptyState>
          )}
        </Panel>
        <Panel title="执行前审阅" subtitle="权限和预算绑定已审阅版本">
          <div className="space-y-4 text-sm">
            <div>
              <h3 className="font-semibold">冻结验证判据</h3>
              {(
                [
                  ["原始故障", draft.verification_oracle.failure_assertions],
                  ["验收断言", draft.verification_oracle.acceptance_assertions],
                  ["回归断言", draft.verification_oracle.regression_assertions],
                ] as const
              ).map(([label, items]) => (
                <div key={label} className="mt-2">
                  <strong className="text-xs text-ink-secondary">
                    {label}
                  </strong>
                  <ul className="list-inside list-disc">
                    {items.map((value, i) => (
                      <li key={i}>{value}</li>
                    ))}
                  </ul>
                </div>
              ))}
              <p className="mt-2 break-all text-xs text-ink-muted">
                Oracle 文件：
                {draft.verification_oracle.files
                  .map((file) => file.path)
                  .join("、") ||
                  "演示草案未提供测试文件；真实执行须后端冻结完整 Oracle。"}
              </p>
            </div>
            <div>
              <h3 className="font-semibold">运行环境</h3>
              <p>{draft.environment_spec.base_image}</p>
              <p>{draft.environment_spec.dependencies.join("、")}</p>
              <p>
                {draft.environment_spec.cpu_millicores / 1000} CPU ·{" "}
                {Math.round(draft.environment_spec.memory_bytes / 1048576)} MiB
                RAM
              </p>
            </div>
            <div>
              <h3 className="font-semibold">写入与网络边界</h3>
              <p className="break-all">
                可写：{draft.execution_scope.writable_paths.join("、") || "无"}
              </p>
              <p className="break-all">
                准备期联网：
                {draft.execution_scope.setup_network_hosts.join("、") ||
                  "禁止外部网络"}
              </p>
              <p>执行与验证阶段断网；验证由独立只读容器进行。</p>
            </div>
            <Budget value={draft.budget} />
            <p className="break-all text-xs text-ink-muted">
              草案 v{draft.reference.version} · {draft.reference.content_hash}
            </p>
            <Button
              variant="primary"
              className="max-w-full whitespace-normal"
              disabled={!canConfirm || !selected.length || confirm.isPending}
              onClick={() => confirm.mutate()}
            >
              {confirm.isPending ? "提交确认中…" : "确认资料包并开始实验"}
            </Button>
            <p className="text-xs text-ink-muted">
              已选择 {selected.length} 个方案。
              {task.package_version
                ? "已确认方案包已冻结。"
                : "未选择方案时不可确认。"}
            </p>
            {confirm.isError && <ErrorNotice message={confirm.error.message} />}
          </div>
        </Panel>
      </div>
    </div>
  );
}
export function M1Research() {
  const task = useOutletContext<Schema["TaskDetail"]>();
  const hasPlan =
    task.waiting_reason === "confirm_package" || Boolean(task.latest_run_id);
  const plan = useQuery({
    queryKey: ["plan", task.id],
    queryFn: () => api.plan(task.id),
    enabled: hasPlan,
    retry: false,
  });
  const goal = useQuery({
    queryKey: ["goal", task.id],
    queryFn: () => api.goal(task.id),
    retry: false,
  });
  if (!hasPlan)
    return (
      <EmptyState title="等待研究生成方案草案">
        新结果将通过事件同步到此页面。
      </EmptyState>
    );
  if (plan.isPending || goal.isPending) return <Skeleton />;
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
  return (
    <Review
      key={`${task.id}:${plan.data.reference.content_hash}`}
      task={task}
      draft={plan.data}
      mode={goal.data.research_mode}
    />
  );
}
