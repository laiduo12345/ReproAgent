import { ArrowDownToLine, Copy, Search, X } from "lucide-react";
import { useLayoutEffect, useMemo, useRef, useState } from "react";
import type { TaskEvent } from "./api/contracts";
import { Button } from "./components";

type Props = {
  events: TaskEvent[];
  visible: boolean;
  loading: boolean;
  failed: boolean;
};

const pageSize = 100;
const clock = new Intl.DateTimeFormat("zh-CN", { timeStyle: "medium", hour12: false });

export function ExecutionTerminal({ events, visible, loading, failed }: Props) {
  const [filter, setFilter] = useState("");
  const [follow, setFollow] = useState(true);
  const [pausedAt, setPausedAt] = useState(0);
  const [count, setCount] = useState(pageSize);
  const [copyLabel, setCopyLabel] = useState("复制");
  const viewport = useRef<HTMLDivElement>(null);
  const prepend = useRef<number | null>(null);
  const logs = useMemo(() => events.filter((event) => event.type === "log"), [events]);
  const matches = useMemo(() => {
    const q = filter.trim().toLowerCase();
    return q ? logs.filter((e) => e.payload.message.toLowerCase().includes(q)) : logs;
  }, [filter, logs]);
  const unread = follow ? 0 : matches.filter((e) => e.seq > pausedAt).length;
  const end = matches.length - unread;
  const start = Math.max(0, end - count);

  function pause() {
    setPausedAt(logs.at(-1)?.seq ?? 0);
    setFollow(false);
  }
  function resume() {
    setCount(pageSize);
    setFollow(true);
  }
  useLayoutEffect(() => {
    const node = viewport.current;
    if (!node || !visible) return;
    if (follow) node.scrollTop = node.scrollHeight;
    else if (prepend.current !== null) node.scrollTop = node.scrollHeight - prepend.current;
    prepend.current = null;
  }, [matches, visible, follow, count]);

  async function copy() {
    try {
      await navigator.clipboard.writeText(
        matches.map((e) => "[" + e.seq + "] " + e.timestamp + " " + e.payload.message).join("\n"),
      );
      setCopyLabel("已复制");
    } catch {
      setCopyLabel("请手动复制");
    }
    window.setTimeout(() => setCopyLabel("复制"), 2000);
  }
  return (
    <section aria-label="执行日志" className="flex h-full min-w-0 flex-col bg-terminal">
      <div className="flex flex-wrap items-center gap-2 px-3 py-2">
        <label className="mr-auto flex min-w-24 max-w-xs flex-1 items-center gap-2 rounded-md border border-border-strong bg-surface px-2 text-ink-secondary focus-within:border-indigo-400">
          <Search className="size-3.5 shrink-0" aria-hidden="true" />
          <input
            aria-label="筛选日志"
            placeholder="筛选日志"
            value={filter}
            onChange={(e) => {
              setFilter(e.target.value);
              setCount(pageSize);
            }}
            className="min-w-0 flex-1 bg-transparent py-1.5 font-mono text-xs text-ink outline-none"
          />
          {filter && (
            <button aria-label="清除日志筛选" onClick={() => setFilter("")}>
              <X className="size-4" />
            </button>
          )}
        </label>
        <Button
          size="sm"
          aria-pressed={follow}
          title={follow ? "暂停自动滚动" : "恢复自动滚动到底部"}
          onClick={follow ? pause : resume}
        >
          <ArrowDownToLine className="size-3.5" />
          {follow ? "跟随" : "恢复跟随"}
        </Button>
        <Button size="sm" disabled={!matches.length} title="复制符合筛选条件的日志" onClick={copy}>
          <Copy className="size-3.5" />
          {copyLabel}
        </Button>
      </div>
      <div
        ref={viewport}
        tabIndex={0}
        aria-label="终端日志"
        className="min-h-0 flex-1 overflow-auto overscroll-contain px-3 py-1 font-mono text-xs leading-5 tabular-nums [overflow-anchor:none]"
        onScroll={(e) => {
          const node = e.currentTarget;
          if (follow && node.scrollHeight - node.scrollTop - node.clientHeight > 20) pause();
        }}
      >
        {start > 0 && (
          <button
            className="mb-2 text-indigo-300 hover:underline"
            onClick={() => {
              const node = viewport.current!;
              prepend.current = node.scrollHeight - node.scrollTop;
              pause();
              setCount((v) => v + pageSize);
            }}
          >
            加载更早的日志（还有 {start} 条）
          </button>
        )}
        {matches.slice(start, end).map((event) => (
          <div key={event.event_id} className="flex items-start gap-3 py-0.5 hover:bg-white/5">
            <span className="min-w-8 shrink-0 select-none border-r border-border pr-2 text-right text-ink-muted">
              {event.seq}
            </span>
            <time
              className="hidden shrink-0 text-ink-secondary @min-[520px]/task:inline"
              dateTime={event.timestamp}
            >
              {clock.format(new Date(event.timestamp))}
            </time>
            <span
              className={
                "min-w-0 whitespace-pre-wrap [overflow-wrap:anywhere] " +
                (event.payload.channel === "stderr"
                  ? "text-rose-300"
                  : event.payload.channel === "system"
                    ? "text-indigo-200"
                    : "text-ink")
              }
            >
              {event.payload.message}
            </span>
          </div>
        ))}
        {!end && !unread && (
          <div className="py-10 text-center font-sans text-ink-secondary">
            {failed
              ? "历史记录未完整载入"
              : loading
                ? "正在恢复日志…"
                : filter
                  ? "暂无匹配日志"
                  : "本次运行暂无日志"}
          </div>
        )}
      </div>
      <div className="flex flex-wrap justify-between gap-2 border-t border-border bg-sidebar px-4 py-2 text-xs text-ink-secondary">
        <span className="tabular-nums">
          {end - start} / {logs.length} 条日志
        </span>
        {!follow ? (
          <button className="text-indigo-300 hover:underline" onClick={resume}>
            {unread > 0 && unread + " 条新日志 · "}回到底部
          </button>
        ) : (
          <span>{failed ? "记录不完整" : loading ? "正在补齐历史…" : "跟随最新日志"}</span>
        )}
      </div>
    </section>
  );
}
