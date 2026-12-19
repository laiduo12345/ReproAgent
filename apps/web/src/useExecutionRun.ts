import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo } from "react";
import { reportQuery, reportFileQuery } from "./api/execution-artifacts";
import { api, ApiRequestError } from "./api/client";
import type { Schema } from "./api/contracts";
import { frozenPackage, reportDetails } from "./api/report";
import { executionView, projectExecution } from "./execution-timeline";
import { isTerminal } from "./task-events";
import { useTaskEvents } from "./TaskEventProvider";

export function useExecutionRun(task: Schema["TaskDetail"], runId: string) {
  const client = useQueryClient();
  const id = task.id;
  const terminal = isTerminal(task.status);
  const replay = useTaskEvents();
  const events = useMemo(
    () => replay.events.filter((event) => event.run_id === runId),
    [replay.events, runId],
  );
  const stream = { ...replay, events };
  const projection = useMemo(() => projectExecution(events), [events]);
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
    ...reportQuery(id, runId),
    enabled: terminal || published,
  });
  const unpublished = report.error instanceof ApiRequestError && report.error.status === 404;
  const artifact = report.data?.report;
  const primary = report.data?.verification;
  const timeline = executionView(projection, task, mismatch ? null : progress.data, primary?.verdict);
  const evidence = useQuery({
    ...reportFileQuery(id, runId, artifact),
    enabled: !!artifact && !!primary && timeline.structured,
    select: (file) => {
      const details = reportDetails(file, primary!, task.package_version);
      // Published reports include variable values. Match the name-only policy of live logs.
      for (const [id, changes] of details.changes) {
        details.changes.set(id, changes.map(line => line.startsWith("环境变量 ")
          ? line.split("  ", 1)[0] : line));
      }
      return details;
    },
  });
  const attempts = useQuery({
    ...reportFileQuery(id, runId, artifact),
    select: (file) => file.attempts,
  });
  const noPatch =
    attempts.isSuccess && attempts.data.every((item) => !item.artifact && !item.error);
  const showReview = !!artifact && !attempts.isPending && !noPatch;
  const versions = useQuery({
    queryKey: ["research-versions", id, task.revision],
    queryFn: () => api.researchVersions(id),
    enabled: showReview && !!task.package_version,
    retry: false,
  });
  const frozen = frozenPackage({
    task_id: id, run_id: runId, package_version: task.package_version ?? null,
  }, versions.data);
  function refresh() {
    void client.invalidateQueries({ queryKey: ["task", id] });
    void progress.refetch();
    void stream.retryHistory();
    if (terminal || published) void report.refetch();
  }
  return {
    stream,
    timeline,
    evidence,
    terminal,
    report,
    attempts,
    noPatch,
    showReview,
    candidates: frozen?.candidates ?? [],
    unpublished,
    refresh,
    mismatch,
    progress: mismatch ? null : progress.data,
    progressError: progress.error,
    retryProgress: progress.refetch,
  };
}

export type ExecutionRun = ReturnType<typeof useExecutionRun>;
