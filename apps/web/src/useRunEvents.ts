import { useInfiniteQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "./api/client";
import { mergeEvents, type Schema, type TaskEvent, type TaskStatus } from "./api/contracts";

export function isTerminal(status: TaskStatus) {
  return status === "COMPLETED" || status === "CANCELLED" || status === "FAILED";
}

function decode(data: string, taskId: string): TaskEvent {
  const event: TaskEvent = JSON.parse(data);
  if (
    event.task_id !== taskId ||
    !event.event_id ||
    typeof event.event_id !== "string" ||
    (event.run_id != null && typeof event.run_id !== "string") ||
    typeof event.timestamp !== "string" ||
    !Number.isFinite(Date.parse(event.timestamp)) ||
    !Number.isSafeInteger(event.seq) ||
    event.seq < 1 ||
    !event.payload ||
    (event.type === "log" && typeof event.payload.message !== "string")
  )
    throw new Error("无效的任务事件");
  return event;
}

// The parent remounts this hook for each (task, run). Cursors cover the task,
// while only records belonging to this run can enter the terminal or end its stream.
export function useRunEvents(task: Schema["TaskDetail"], runId: string) {
  const client = useQueryClient();
  const taskId = task.id;
  const terminal = isTerminal(task.status);
  const history = useInfiniteQuery({
    queryKey: ["events", taskId, runId],
    queryFn: ({ pageParam, signal }) => api.events(taskId, pageParam, 50, signal),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (page) => page.next_cursor ?? undefined,
    retry: false,
    refetchOnWindowFocus: false,
  });
  const { hasNextPage, isFetching, isError, fetchNextPage, refetch } = history;
  useEffect(() => {
    if (hasNextPage && !isFetching && !isError) void fetchNextPage();
  }, [hasNextPage, isFetching, isError, fetchNextPage]);

  const pages = history.data?.pages;
  const archived = useMemo(
    () =>
      pages?.flatMap((page) =>
        page.items.filter((e) => e.task_id === taskId && e.run_id === runId),
      ) ?? [],
    [pages, taskId, runId],
  );
  const [live, setLive] = useState<TaskEvent[]>([]);
  const [connection, setConnection] = useState("读取历史");
  const [retry, setRetry] = useState(0);
  const [initialSeq, setInitialSeq] = useState<number | null>(null);
  const [ended, setEnded] = useState(false);
  const cursor = useRef(0);
  const archivedEnd = archived.some(
    (e) => e.type === "task.status_changed" && isTerminal(e.payload.status),
  );
  const stopped = ended || archivedEnd || (terminal && initialSeq === null);

  useEffect(() => {
    if (!terminal && initialSeq === null && (pages || isError)) {
      setInitialSeq(pages?.[0].items.at(-1)?.seq ?? 0);
    }
  }, [terminal, initialSeq, pages, isError]);

  // A status read can overtake the last log. Keep listening until the end
  // event arrives, and reconcile from storage if the connection went away.
  useEffect(() => {
    if (!terminal || stopped) return;
    let disposed = false;
    const timer = window.setTimeout(async () => {
      const snapshot = await refetch({ cancelRefetch: false });
      if (!disposed && snapshot.isSuccess && !snapshot.data.pages.at(-1)?.next_cursor) {
        setEnded(true);
      }
    }, 2000);
    return () => {
      disposed = true;
      window.clearTimeout(timer);
    };
  }, [terminal, stopped, refetch]);

  useEffect(() => {
    if (initialSeq === null || stopped) return;
    const source = new EventSource(
      api.eventStreamUrl(taskId, Math.max(initialSeq, cursor.current)),
    );
    setConnection("连接中");
    let timer: number | undefined;
    let queued: TaskEvent[] = [];
    function refresh() {
      void client.invalidateQueries({ queryKey: ["task", taskId] });
      void client.invalidateQueries({ queryKey: ["progress", taskId] });
    }
    function flush() {
      window.clearTimeout(timer);
      timer = undefined;
      const batch = queued;
      queued = [];
      const rows = batch.filter((event) => event.run_id === runId);
      if (rows.length) setLive((previous) => mergeEvents(previous, rows));
      if (
        batch.some((e) => e.type === "task.status_changed") ||
        rows.some((e) => e.type === "execution.stage_changed" || e.type === "report.ready")
      ) {
        refresh();
        void client.invalidateQueries({ queryKey: ["tasks"] });
        void client.invalidateQueries({ queryKey: ["dashboard"] });
      }
      if (rows.some((e) => e.type === "report.ready")) {
        void client.invalidateQueries({ queryKey: ["report", taskId, runId] });
      }
    }
    function close() {
      source.onmessage = source.onopen = source.onerror = null;
      source.close();
    }
    source.onopen = () => {
      setConnection("已连接");
      refresh();
    };
    source.onmessage = ({ data }) => {
      let event: TaskEvent;
      try {
        event = decode(data, taskId);
      } catch {
        flush();
        close();
        setConnection("事件解析失败");
        return;
      }
      cursor.current = Math.max(cursor.current, event.seq);
      queued.push(event);
      if (
        event.run_id === runId &&
        event.type === "task.status_changed" &&
        isTerminal(event.payload.status)
      ) {
        flush();
        close();
        setEnded(true);
      } else if (timer === undefined) {
        timer = window.setTimeout(flush, 60);
      }
    };
    source.onerror = () => {
      flush();
      setConnection(
        source.readyState === EventSource.CLOSED ? "连接已关闭" : "连接中断，等待自动重连",
      );
    };
    return () => {
      close();
      if (queued.length) flush();
    };
  }, [taskId, runId, initialSeq, stopped, retry, client]);

  const events = useMemo(() => mergeEvents(archived, live), [archived, live]);
  return {
    events,
    connection,
    stopped,
    loading: history.isPending || hasNextPage || history.isRefetching,
    error: history.error,
    retryHistory: () => (history.isFetchNextPageError ? fetchNextPage() : refetch()),
    reconnect: () => setRetry((v) => v + 1),
  };
}
