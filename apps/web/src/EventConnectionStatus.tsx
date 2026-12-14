import type { Schema } from "./api/contracts";
import { isTerminal } from "./task-events";
import { useTaskEvents } from "./TaskEventProvider";

export function EventConnectionStatus({ task, execution }: {
  task: Schema["TaskDetail"];
  execution: boolean;
}) {
  const { connection, stopped, loading, error, reconnect, retryHistory } = useTaskEvents();
  const connected = connection === "已连接" && !stopped;
  const retry = !stopped && !connected && connection !== "读取历史" && connection !== "连接中";
  const label = stopped && !error && !loading
    ? execution ? "运行已结束 · 历史日志" : "已结束 · 历史已同步"
    : isTerminal(task.status)
      ? execution ? "运行结束 · 正在补齐日志" : "正在补齐历史"
      : "事件流：" + connection;
  return (
    <div className="flex flex-wrap items-center gap-2 text-xs text-ink-secondary" role="status">
      <span className="flex items-center gap-1.5">
        <span className={"size-1.5 rounded-full " +
          (error || retry ? "bg-amber-400" : connected ? "bg-emerald-400" : "bg-ink-muted")} />
        {label}
      </span>
      {loading && connected && <span>补齐历史中</span>}
      {error && (
        <button className="text-amber-200 hover:underline" title={error.message} onClick={retryHistory}>
          历史未完整载入，重试
        </button>
      )}
      {retry && (
        <button className="text-indigo-300 hover:underline" onClick={reconnect}>
          {execution ? "重新连接日志流" : "重新连接"}
        </button>
      )}
    </div>
  );
}
