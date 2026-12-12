import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect } from "react";
import { readArtifactText } from "./api/artifacts";
import { reportAttempts } from "./api/execution-artifacts";
import { api, ApiRequestError } from "./api/client";
import type { Schema } from "./api/contracts";
import { isTerminal, useRunEvents } from "./useRunEvents";

export function useExecutionRun(task: Schema["TaskDetail"], runId: string) {
  const client = useQueryClient();
  const id = task.id;
  const terminal = isTerminal(task.status);
  const stream = useRunEvents(task, runId);
  const progress = useQuery({
    queryKey: ["progress", id, runId],
    queryFn: () => api.progress(id),
    retry: false,
    refetchInterval: (query) => {
      if (terminal && (!query.state.data || query.state.data.run_id === runId)) return false;
      return query.state.data?.run_id !== runId || stream.connection !== "已连接" ? 5000 : false;
    },
  });
  const mismatch = !!progress.data && progress.data.run_id !== runId;
  const status = progress.data?.status;
  const finished = status === "FINISHED" || status === "FAILED" || status === "CANCELLED";
  useEffect(() => {
    if (mismatch || (!terminal && (stream.stopped || finished || progress.isError))) {
      void client.invalidateQueries({ queryKey: ["task", id] });
    }
  }, [
    client,
    id,
    mismatch,
    stream.stopped,
    finished,
    terminal,
    progress.isError,
    progress.dataUpdatedAt,
  ]);

  const published = stream.events.some((event) => event.type === "report.ready");
  const report = useQuery({
    queryKey: ["report", id, runId],
    enabled: terminal || published,
    retry: false,
    queryFn: async () => {
      const data = await api.report(id, runId);
      if (data.run_id !== runId) throw new Error("报告与当前运行不匹配。");
      return data;
    },
  });
  const unpublished = report.error instanceof ApiRequestError && report.error.status === 404;
  const artifact = report.data?.report;
  const attempts = useQuery({
    queryKey: ["run-attempts", id, runId, artifact?.artifact_id, artifact?.sha256],
    enabled: !!artifact,
    queryFn: async ({ signal }) => {
      if (!artifact) throw new Error("报告尚未发布。");
      return reportAttempts(await readArtifactText(id, artifact, signal), id, runId);
    },
    retry: false,
  });
  const noPatch =
    attempts.isSuccess && attempts.data.every((item) => !item.artifact && !item.error);
  const showReview = !!artifact && !attempts.isPending && !noPatch;
  function refresh() {
    void client.invalidateQueries({ queryKey: ["task", id] });
    void progress.refetch();
    void stream.retryHistory();
    if (terminal || published) void report.refetch();
  }
  return {
    stream,
    terminal,
    report,
    attempts,
    noPatch,
    showReview,
    unpublished,
    refresh,
    mismatch,
    progress: mismatch ? null : progress.data,
    progressError: progress.error,
    retryProgress: progress.refetch,
  };
}

export type ExecutionRun = ReturnType<typeof useExecutionRun>;
