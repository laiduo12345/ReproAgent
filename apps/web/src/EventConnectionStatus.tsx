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
  const syncing = !error && !stopped && (isTerminal(task.status) || (loading && connected));
  if (!retry && !error && !syncing) return null;
  const label = connection === "连接中断，等待自动重连" ? "连接已中断，正在重新连接"
    : connection === "事件解析失败" ? "部分更新无法读取" : "连接已关闭";
  return (
    <div className="flex flex-wrap items-center gap-2 text-xs text-ink-secondary" role="status">
      {retry ? <span className="text-amber-200">{label}</span>
        : syncing && <span>{execution ? "正在补齐日志" : "正在补齐历史"}</span>}
      {error && (
        <button className="text-amber-200 hover:underline" title={error.message} onClick={retryHistory}>
          历史记录加载不完整，点击重试
        </button>
      )}
      {retry && (
        <button className="text-indigo-300 hover:underline" onClick={reconnect}>
          重新连接
        </button>
      )}
    </div>
  );
}
