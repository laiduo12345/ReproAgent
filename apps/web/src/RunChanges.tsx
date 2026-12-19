import { useQuery } from "@tanstack/react-query";
import { useState } from "react";
import { artifactUrl } from "./api/client";
import { readArtifactText } from "./api/artifacts";
import type { Schema } from "./api/contracts";
import type { ExecutionRun } from "./useExecutionRun";
import { attemptLabels } from "./run-labels";
import { CodeDiffViewer } from "./CodeDiffViewer";
import { EmptyState, ErrorNotice } from "./components";

type Props = {
  taskId: string;
  report: Schema["ArtifactRef"];
  attempts: ExecutionRun["attempts"];
  candidates: ExecutionRun["candidates"];
};

export function ReportDownload({ taskId, report }: Pick<Props, "taskId" | "report">) {
  return (
    <a
      className="text-xs text-indigo-300 underline underline-offset-4"
      href={artifactUrl(taskId, report.artifact_id)}
    >
      下载原始报告
    </a>
  );
}

export function RunChanges({ taskId, report, attempts, candidates }: Props) {
  const labels = attemptLabels(attempts.data ?? [], candidates);
  const [selected, setSelected] = useState("");
  const current =
    attempts.data?.find((a) => a.attemptId === selected) ??
    attempts.data?.find((a) => a.artifact) ??
    attempts.data?.[0];

  return (
    <div className="flex h-full min-w-0 flex-col gap-3 overflow-auto bg-sidebar pt-3">
      <div className="flex flex-wrap items-center justify-between gap-2 px-4">
        {attempts.data && attempts.data.length > 1 && (
          <select
            aria-label="选择方案执行的补丁"
            className="min-w-0 max-w-full flex-1 rounded-md border border-border-strong bg-surface p-2 text-xs"
            value={current?.attemptId}
            onChange={(event) => setSelected(event.target.value)}
          >
            {attempts.data.map((item) => (
              <option key={item.attemptId} value={item.attemptId}>
                {labels.get(item.attemptId)}
                {item.error ? " · 引用异常" : item.artifact ? "" : " · 无补丁"}
              </option>
            ))}
          </select>
        )}
        <ReportDownload taskId={taskId} report={report} />
      </div>
      {attempts.isError && (
        <ErrorNotice message={attempts.error.message} retry={() => void attempts.refetch()} />
      )}
      {current?.error ? (
        <ErrorNotice message={current.error} />
      ) : current?.artifact ? (
        <PatchPreview
          key={current.attemptId}
          taskId={taskId}
          label={labels.get(current.attemptId)!}
          artifact={current.artifact}
        />
      ) : (
        attempts.isSuccess && <EmptyState title="本次尝试未产出补丁" />
      )}
    </div>
  );
}

export function PatchPreview({
  taskId,
  label,
  artifact,
}: {
  taskId: string;
  label: string;
  artifact: Schema["ArtifactRef"];
}) {
  const query = useQuery({
    queryKey: ["patch", taskId, artifact.artifact_id, artifact.sha256],
    retry: false,
    queryFn: ({ signal }) => readArtifactText(taskId, artifact, signal),
  });
  return (
    <div className="flex min-h-0 flex-1 flex-col gap-3">
      <div className="flex flex-wrap items-center justify-between gap-2 px-4 text-xs text-ink-secondary">
        <span className="break-all">
          {label}
        </span>
        <a
          className="text-indigo-300 underline underline-offset-4"
          href={artifactUrl(taskId, artifact.artifact_id)}
        >
          下载原始补丁
        </a>
      </div>
      {query.isPending && <p className="px-4 text-xs text-ink-secondary">正在校验补丁…</p>}
      {query.isError && (
        <ErrorNotice message={query.error.message} retry={() => void query.refetch()} />
      )}
      {query.data !== undefined &&
        (query.data.trim() ? (
          /^(diff --git |--- |@@ )/m.test(query.data) ? (
            <CodeDiffViewer diff={query.data} />
          ) : (
            <div className="overflow-auto px-4">
              <p className="mb-2 text-xs text-[#A1A9BC]">
                工件未包含可识别的 Unified Diff，按原文展示。
              </p>
              <pre className="overflow-x-auto text-xs text-[#D4DCEB]">{query.data}</pre>
            </div>
          )
        ) : (
          <EmptyState title="补丁内容为空" />
        ))}
    </div>
  );
}
