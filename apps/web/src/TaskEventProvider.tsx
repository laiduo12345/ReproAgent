import {
  createContext, useContext, useEffect, useEffectEvent, useRef, useState, type ReactNode,
} from "react";
import { useQueryClient, type QueryClient } from "@tanstack/react-query";
import { acceptFrame, MissingDeltaError } from "./clarification";
import { api } from "./api/client";
import type { Schema, TaskEvent } from "./api/contracts";
import { checkEvent, isCurrentEnd, isTerminal, TaskEventBuffer } from "./task-events";

type Task = Schema["TaskDetail"];
type Connection = "读取历史" | "连接中" | "已连接" | "连接中断，等待自动重连" | "连接已关闭" | "事件解析失败";

// Only invalidate affected resources once per batch. Replaying events must
// never send a command, change a selection or confirm a draft.
function refreshResources(client: QueryClient, task: Task, batch: TaskEvent[]) {
  const keys = new Set<string>();
  for (const event of batch) {
    switch (event.type) {
      case "model.changed":
        keys.add("model-selection");
        keys.add("consent");
        keys.add("approvals");
        break;
      case "message.added": {
        const rows = client.getQueryData<Schema["TaskMessage"][]>(["messages", task.id]);
        if (!rows?.some(row => row.message_id === event.payload.message_id)) keys.add("messages");
        break;
      }
      case "goal.updated":
        if (client.getQueryData<Schema["GoalCardVersion"]>(["goal", task.id])?.content_hash ===
            event.payload.version.content_hash) break;
        keys.add("goal");
        keys.add("task");
        keys.add("tasks");
        break;
      case "research.outcome":
      case "plan.updated":
        keys.add("research-outcome");
        keys.add("plan");
        keys.add("task");
        break;
      case "task.status_changed":
        if (event.payload.revision <= task.revision) break;
        keys.add("task");
        keys.add("tasks");
        keys.add("dashboard");
        if (task.latest_run_id) keys.add("progress");
        break;
      case "execution.stage_changed":
      case "report.ready":
        if (event.run_id !== task.latest_run_id) break;
        keys.add("progress");
        keys.add("task");
        if (event.type === "report.ready") keys.add("report");
        break;
    }
  }
  for (const key of keys) {
    const queryKey = key === "tasks" || key === "dashboard" ? [key]
      : key === "report" ? [key, task.id, task.latest_run_id] : [key, task.id];
    void client.invalidateQueries({ queryKey });
  }
}

// The provider is keyed by task, not by stage or run. A cursor can only
// outlive the route together with its records, never as a standalone offset.
function useTaskStream(task: Task) {
  const client = useQueryClient();
  const id = task.id;
  const [buffer] = useState(() =>
    client.getQueryData<TaskEventBuffer>(["taskReplay", id]) ?? new TaskEventBuffer(),
  );
  const [events, setEvents] = useState(() => buffer.flush());
  const cursor = useRef(events.at(-1)?.seq ?? 0);
  const [live, setLive] = useState<{
    revision: number; job_id: string; seq: number; stage: string; reasoning: string; text: string;
  }>();
  const [ready, setReady] = useState(false);
  const [connection, setConnection] = useState<Connection>("读取历史");
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<Error | null>(null);
  const [historyAttempt, setHistoryAttempt] = useState(0);
  const [streamAttempt, setStreamAttempt] = useState(0);
  const [closedAt, setClosedAt] = useState<number | null>(null);
  const terminal = isTerminal(task.status);
  const stopped = closedAt !== null && closedAt >= task.revision;
  const historyOnly = useRef(terminal);
  const currentTask = useEffectEvent(() => task);
  const retryHistory = () => setHistoryAttempt((n) => n + 1);
  const reconnect = () => setStreamAttempt((n) => n + 1);

  useEffect(() => () => {
    client.setQueryData(["taskReplay", id], buffer);
  }, [buffer, client, id]);

  useEffect(() => {
    const controller = new AbortController();
    const { signal } = controller;
    const snapshot = currentTask();
    const finalRead = isTerminal(snapshot.status);
    setLoading(true);
    setError(null);
    async function loadHistory() {
      let pageCursor: string | undefined;
      let lastPaint = 0;
      const messageEvents: Schema["MessageAdded"][] = [];
      let latestStatus: Schema["TaskStatusChanged"] | undefined;
      do {
        const page = await api.events(id, pageCursor, pageCursor ? 100 : 50, signal);
        if (signal.aborted) return;
        const items = page.items.map((row) => checkEvent(row, id));
        for (const row of items) {
          buffer.add(row);
          if (row.type === "task.status_changed") latestStatus = row;
          if (row.type === "message.added") messageEvents.push(row);
        }
        if (!pageCursor) {
          // Use the task-wide first page even if none of its rows belong
          // to the displayed run. Subsequent pages overlap the live stream.
          cursor.current = Math.max(cursor.current, items.at(-1)?.seq ?? 0);
          setReady(true);
        }
        if (page.next_cursor && page.next_cursor === pageCursor) throw new Error("历史分页游标未推进");
        pageCursor = page.next_cursor ?? undefined;
        if (!pageCursor || !lastPaint || performance.now() - lastPaint >= 80) {
          setEvents(buffer.flush());
          lastPaint = performance.now();
        }
      } while (pageCursor);

      const current = currentTask();
      if (messageEvents.length) {
        const known = new Set(client.getQueryData<Schema["TaskMessage"][]>(["messages", id])?.map(m => m.message_id));
        const gap = messageEvents.find(event => !known.has(event.payload.message_id));
        if (gap) refreshResources(client, current, [gap]);
      }
      if (latestStatus && latestStatus.payload.revision > current.revision) {
        refreshResources(client, current, [latestStatus]);
        void client.invalidateQueries({ queryKey: ["goal", id] });
      }
      if (latestStatus && isCurrentEnd(latestStatus, current)) {
        setClosedAt(latestStatus.payload.revision);
      } else if (finalRead) {
        setClosedAt(snapshot.revision);
      }
    }
    void loadHistory().catch((reason: Error) => {
      if (signal.aborted) return;
      setError(reason);
      setEvents(buffer.flush());
      setReady(true);
    }).finally(() => {
      if (!signal.aborted) setLoading(false);
    });
    return () => controller.abort();
  }, [id, buffer, client, historyAttempt]);

  // REST can observe the transaction before the last SSE frames arrive.
  // A terminal snapshot read from the start needs history only.
  useEffect(() => {
    if (!terminal) historyOnly.current = false;
    if (!terminal || stopped || historyOnly.current) return;
    const timer = window.setTimeout(retryHistory, 2000);
    return () => window.clearTimeout(timer);
  }, [terminal, stopped]);

  useEffect(() => {
    if (!ready || stopped || historyOnly.current || typeof EventSource === "undefined") return;
    const source = new EventSource(api.eventStreamUrl(id, cursor.current));
    setConnection("连接中");
    let timer: number | undefined;
    let pending: TaskEvent[] = [];
    let closed = false;
    function close() {
      closed = true;
      source.onmessage = source.onopen = source.onerror = null;
      source.close();
    }
    function flush() {
      window.clearTimeout(timer);
      timer = undefined;
      if (!pending.length) return;
      setEvents(buffer.flush());
      refreshResources(client, currentTask(), pending);
      pending = [];
    }
    source.onopen = () => {
      if (closed) return;
      setConnection("已连接");
    };
    source.addEventListener?.("research_live", event => {
      if (closed) return;
      try {
        const frame = JSON.parse((event as MessageEvent<string>).data);
        if (!["text","reasoning","stage","job_id"].every(k => typeof frame[k] === "string")) return;
        setLive(last => last?.job_id === frame.job_id && last!.seq >= frame.seq ? last : frame);
      } catch { /* Next preview is a complete snapshot. */ }
    });
    source.addEventListener?.("clarification", (event) => {
      if (closed) return;
      try {
        acceptFrame(client, id, (event as MessageEvent<string>).data);
      } catch (reason) {
        flush();
        close();
        if (reason instanceof MissingDeltaError) {
          reconnect();
          return;
        }
        setConnection("事件解析失败");
      }
    });
    source.onmessage = ({ data }) => {
      if (closed) return;
      let event: TaskEvent;
      try {
        event = checkEvent(JSON.parse(data), id);
      } catch {
        flush();
        close();
        setConnection("事件解析失败");
        return;
      }
      // A history page can win the race for a new record. Its first live
      // delivery still needs to refresh the corresponding REST resources.
      const advances = event.seq > cursor.current;
      if (advances) cursor.current = event.seq;
      if (buffer.add(event) || advances) pending.push(event);
      if (event.type === "task.status_changed" && isCurrentEnd(event, currentTask())) {
        flush();
        close();
        setClosedAt(event.payload.revision);
      } else if (timer === undefined && pending.length) {
        timer = window.setTimeout(flush, 60);
      }
    };
    source.onerror = () => {
      if (closed) return;
      window.dispatchEvent(new Event("repro:check"));
      flush();
      setConnection(source.readyState === EventSource.CLOSED ? "连接已关闭" : "连接中断，等待自动重连");
    };
    return () => {
      if (!closed) close();
      window.clearTimeout(timer);
      // A manual retry can replace this source before the batch timer fires.
      if (pending.length) setEvents(buffer.flush());
    };
  }, [id, ready, stopped, streamAttempt, buffer, client]);

  useEffect(() => {
    function online() {
      if (error) retryHistory();
      if (!stopped && connection !== "已连接") reconnect();
    }
    function resume() {
      retryHistory();
      if (!stopped) reconnect();
    }
    window.addEventListener("online", online);
    window.addEventListener("repro:resume", resume);
    return () => {
      window.removeEventListener("online", online);
      window.removeEventListener("repro:resume", resume);
    };
  }, [error, stopped, connection]);

  return { live: live?.revision === task.revision ? live : undefined, events, connection, stopped, loading, error, retryHistory, reconnect };
}

const EventContext = createContext<ReturnType<typeof useTaskStream> | null>(null);

export function TaskEventProvider({ task, children }: {
  task: Task;
  children: ReactNode;
}) {
  const stream = useTaskStream(task);
  return <EventContext.Provider value={stream}>{children}</EventContext.Provider>;
}

export function useTaskEvents() {
  const stream = useContext(EventContext);
  if (!stream) throw new Error("任务事件需要 TaskEventProvider");
  return stream;
}
