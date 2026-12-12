import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api } from "./api/client";
import type { TaskEvent } from "./api/contracts";

export function useGoalStream(taskId?: string) {
  const client = useQueryClient();
  const [status, setStatus] = useState("连接中");

  useEffect(() => {
    if (!taskId) return;
    const cursorKey = ["goalStreamSeq", taskId];
    let cursor = client.getQueryData<number>(cursorKey) ?? 0;
    const source = new EventSource(api.eventStreamUrl(taskId, cursor));
    const pending = new Set<"task" | "messages" | "goal" | "tasks" | "dashboard">();
    let timer: number | undefined;

    // Replay and a single API write can both deliver many events in one burst.
    function flush() {
      timer = undefined;
      for (const key of pending) {
        const queryKey = key === "tasks" || key === "dashboard" ? [key] : [key, taskId];
        void client.invalidateQueries({ queryKey });
      }
      pending.clear();
    }

    source.onopen = () => setStatus("实时同步");
    source.onmessage = ({ data }) => {
      let event: TaskEvent;
      try {
        event = JSON.parse(data);
      } catch {
        setStatus("事件解析失败，请刷新页面");
        source.close();
        return;
      }
      // Task streams are ordered by seq, with gaps allowed between events.
      if (event?.task_id !== taskId || !Number.isSafeInteger(event.seq) || event.seq <= cursor) return;
      cursor = event.seq;
      switch (event.type) {
        case "message.added":
          pending.add("messages");
          break;
        case "goal.updated":
          pending.add("goal");
          pending.add("task");
          pending.add("tasks");
          break;
        case "task.status_changed":
          pending.add("task");
          pending.add("tasks");
          pending.add("dashboard");
          break;
        default:
          return;
      }
      if (timer === undefined) timer = window.setTimeout(flush, 80);
    };
    source.onerror = () =>
      setStatus(source.readyState === EventSource.CLOSED ? "连接失败" : "连接中断，正在重连");
    return () => {
      source.close();
      window.clearTimeout(timer);
      if (pending.size) flush();
      // Native reconnects use Last-Event-ID. Save the cursor for a later mount.
      if (cursor > 0) client.setQueryData(cursorKey, cursor);
    };
  }, [client, taskId]);

  return status;
}
