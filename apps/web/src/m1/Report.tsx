import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { useOutletContext } from "react-router-dom";
import { api, isMock } from "../api/client";
import type { Schema } from "../api/contracts";
import {
  Button,
  EmptyState,
  ErrorNotice,
  Panel,
  Skeleton,
  StatusBadge,
} from "../components";
import { Notice } from "./shared";

export function M1Report() {
  const task = useOutletContext<Schema["TaskDetail"]>(),
    runId = task.latest_run_id;
  const query = useQuery({
    queryKey: ["report", task.id, runId],
    queryFn: () => api.report(task.id, runId!),
    enabled: Boolean(runId),
    retry: false,
  });
  const [preview, setPreview] = useState<{ name: string; text: string } | null>(
    null,
  );
  const download = useMutation({
    mutationFn: (artifactId?: string) =>
      artifactId
        ? api.downloadArtifact(task.id, artifactId)
        : api.downloadPackage(task.id, runId!),
  });
  const view = useMutation({
    mutationFn: async (artifact: Schema["ArtifactRef"]) => {
      const result = await api.previewArtifact(task.id, artifact.artifact_id);
      setPreview({ name: artifact.artifact_id, text: result });
    },
  });
  if (!runId)
    return (
      <EmptyState title="尚未创建实验运行">
        执行完成并发布报告后可在此查看证据。
      </EmptyState>
    );
  if (query.isPending) return <Skeleton />;
  if (query.isError)
    return (
      <ErrorNotice
        message={query.error.message}
        retry={() => void query.refetch()}
      />
    );
  const report = query.data,
    result = report.verification;
  const baseline = new Map(
    result.baseline_reproduction.assertions.map((assertion) => [
      assertion.assertion_id,
      assertion,
    ]),
  );
  const fixed = new Map(
    result.fix_verification.assertions.map((assertion) => [
      assertion.assertion_id,
      assertion,
    ]),
  );
  const ids = [...new Set([...baseline.keys(), ...fixed.keys()])];
  const artifacts = [
    ...new Map(
      [
        report.report,
        ...report.artifacts,
        ...result.environment_setup.artifacts,
        ...result.baseline_reproduction.artifacts,
        ...result.fix_verification.artifacts,
        ...[
          ...result.environment_setup.assertions,
          ...result.baseline_reproduction.assertions,
          ...result.fix_verification.assertions,
        ].flatMap((assertion) =>
          assertion.evidence ? [assertion.evidence] : [],
        ),
      ].map((ref) => [ref.artifact_id, ref]),
    ).values(),
  ];
  return (
    <div className="space-y-5">
      {isMock && (
        <Notice>
          Mock 验证报告：用于审阅交互，不代表真实故障已被修复或独立验证。
        </Notice>
      )}
      <Panel
        title="独立验证结论"
        headerRight={<StatusBadge status={result.verdict} size="md" />}
      >
        <div className="grid gap-4 md:grid-cols-2">
          <div>
            <h3 className="mb-2 text-sm font-semibold">适用条件</h3>
            <ul className="list-inside list-disc text-sm">
              {result.conditions.map((value, i) => (
                <li key={i}>{value}</li>
              ))}
            </ul>
            {!result.conditions.length && (
              <p className="text-xs text-ink-muted">
                报告未提供额外适用条件；仍需结合三段证据判断。
              </p>
            )}
          </div>
          <div>
            <h3 className="mb-2 text-sm font-semibold">未验证范围</h3>
            <ul className="list-inside list-disc text-sm">
              {result.unverified_boundaries.map((value, i) => (
                <li key={i}>{value}</li>
              ))}
            </ul>
            {!result.unverified_boundaries.length && (
              <p className="text-xs text-ink-muted">
                报告未列出边界，不等同于覆盖所有输入。
              </p>
            )}
          </div>
        </div>
      </Panel>
      <Panel title="三段式判断">
        <div className="grid gap-3 md:grid-cols-3">
          {(
            [
              ["环境准备", result.environment_setup],
              ["原始故障复现", result.baseline_reproduction],
              ["独立验证", result.fix_verification],
            ] as const
          ).map(([label, stage]) => (
            <section
              key={label}
              className="rounded-lg border border-border p-3"
            >
              <h3 className="font-semibold">{label}</h3>
              <p className="mt-1 text-sm">
                {
                  {
                    NOT_RUN: "未运行",
                    PASSED: "通过",
                    FAILED: "失败",
                    INCONCLUSIVE: "证据不足",
                  }[stage.status]
                }
              </p>
              {stage.detail && (
                <p className="mt-2 whitespace-pre-wrap break-words text-xs text-ink-secondary">
                  {stage.detail}
                </p>
              )}
              <p className="mt-1 text-xs text-ink-muted">
                {stage.assertions.filter((item) => item.passed).length} /{" "}
                {stage.assertions.length} 条断言通过
              </p>
            </section>
          ))}
        </div>
      </Panel>
      <Panel title="基线与修复断言对比">
        <div className="overflow-auto">
          <table className="w-full text-left text-xs">
            <thead>
              <tr>
                <th className="p-2">断言</th>
                <th className="p-2">基线预期 / 实际</th>
                <th className="p-2">修复预期 / 实际</th>
                <th className="p-2">修复结果</th>
              </tr>
            </thead>
            <tbody>
              {ids.map((id) => (
                <tr key={id} className="border-t border-border">
                  <td className="p-2">{id}</td>
                  <td className="p-2">
                    {baseline.get(id)
                      ? `${baseline.get(id)!.expected ?? "未提供"} / ${baseline.get(id)!.observed ?? "未提供"}`
                      : "未评测"}
                  </td>
                  <td className="p-2">
                    {fixed.get(id)
                      ? `${fixed.get(id)!.expected ?? "未提供"} / ${fixed.get(id)!.observed ?? "未提供"}`
                      : "未评测"}
                  </td>
                  <td className="p-2">
                    {fixed.has(id)
                      ? fixed.get(id)!.passed
                        ? "通过"
                        : "未通过"
                      : "未评测"}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
        {!ids.length && <EmptyState title="此报告没有断言记录" />}
      </Panel>
      <Panel title="工件与复现材料">
        <dl className="mb-4 break-all text-xs text-ink-secondary">
          <dt>Run / 验证 / 基线 / 尝试</dt>
          <dd>
            {report.run_id} / {result.verification_id} / {result.baseline_id} /{" "}
            {result.attempt_id ?? "无尝试"}
          </dd>
        </dl>
        <ul className="space-y-3">
          {artifacts.map((artifact) => (
            <li
              key={artifact.artifact_id}
              className="flex flex-wrap items-center justify-between gap-3 rounded-lg border border-border p-3"
            >
              <div className="min-w-0 break-all text-sm">
                <strong>{artifact.artifact_id}</strong>
                <p className="text-xs text-ink-muted">
                  {artifact.size_bytes} bytes · SHA-256 {artifact.sha256}
                </p>
              </div>
              <div className="flex gap-2">
                <Button
                  size="sm"
                  disabled={view.isPending}
                  onClick={() => view.mutate(artifact)}
                >
                  预览
                </Button>
                <Button
                  size="sm"
                  disabled={download.isPending}
                  onClick={() => download.mutate(artifact.artifact_id)}
                >
                  下载工件
                </Button>
              </div>
            </li>
          ))}
        </ul>
        <div className="mt-4">
          <Button
            variant="primary"
            disabled={!report.reproduction_package || download.isPending}
            onClick={() => download.mutate(undefined)}
          >
            下载复现包 .zip
          </Button>
          {!report.reproduction_package && (
            <p className="mt-2 text-xs text-ink-muted">此运行未提供复现包。</p>
          )}
        </div>
        {view.isError && <ErrorNotice message={view.error.message} />}{" "}
        {download.isError && <ErrorNotice message={download.error.message} />}
        {preview && (
          <section className="mt-4 rounded-lg border border-border p-3">
            <div className="flex justify-between">
              <h3 className="break-all text-sm font-semibold">
                {preview.name}
              </h3>
              <Button size="sm" onClick={() => setPreview(null)}>
                关闭预览
              </Button>
            </div>
            <pre className="mt-3 max-h-80 overflow-auto whitespace-pre-wrap break-words text-xs">
              {preview.text}
            </pre>
          </section>
        )}
      </Panel>
    </div>
  );
}
