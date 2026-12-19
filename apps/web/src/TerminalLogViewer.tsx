import { useVirtualizer } from "@tanstack/react-virtual";
import { ArrowDownToLine, Copy, Search, X } from "lucide-react";
import { useCallback, useLayoutEffect, useMemo, useRef, useState } from "react";
import type { Schema, TaskEvent } from "./api/contracts";
import { Button } from "./components";

type Props = {
  events: TaskEvent[];
  visible: boolean;
  loading: boolean;
  failed: boolean;
  raw?: boolean;
};

const pageSize = 100;
const clock = new Intl.DateTimeFormat("zh-CN", { timeStyle: "medium", hour12: false });

const executionTools = new Map(Object.entries({
  list_files: "列出文件", list_dir: "浏览目录", read_file: "读取文件", grep_files: "搜索文件",
  write_file: "写入文件", edit_file: "修改文件", delete_file: "删除文件", apply_patch: "应用补丁",
  export_diff: "查看文件差异", read_log_slice: "读取命令日志", exec_cmd: "运行命令",
  run_shell: "运行 Shell 命令", set_variable: "更新环境变量", reset_environment: "还原文件和依赖",
  update_plan: "更新计划",
}));

function logMessage({ channel, message }: Schema["LogPayload"]) {
  if (channel !== "system") return message;
  const released = /^Sandbox ([a-f0-9]{32}) owner_release: destroyed$/.exec(message);
  if (released) return "已释放沙箱 · " + released[1].slice(0, 8);
  const audit = /^execution ([a-z_]+) (completed|denied|failed)$/.exec(message);
  if (!audit) return message;
  const operation = executionTools.get(audit[1]);
  if (!operation) return message;
  if (audit[2] === "denied") return operation + " · 已拒绝";
  if (audit[2] === "failed") return operation + " · 调用失败";
  // A completed command may still return a nonzero exit code.
  return operation + (["exec_cmd", "run_shell"].includes(audit[1]) ? " · 已结束" : " · 已完成");
}

export default function TerminalLogViewer({ events, visible, loading, failed, raw }: Props) {
  const [filter, setFilter] = useState("");
  const [follow, setFollow] = useState(true);
  const [pausedAt, setPausedAt] = useState(0);
  const [count, setCount] = useState(pageSize);
  const [copyLabel, setCopyLabel] = useState("复制");
  const viewport = useRef<HTMLDivElement>(null);
  const logs = useMemo(() => events.filter((event) => event.type === "log"), [events]);
  const matches = useMemo(() => {
    const q = filter.trim().toLowerCase();
    return q ? logs.filter((e) => e.payload.message.toLowerCase().includes(q) ||
      logMessage(e.payload).toLowerCase().includes(q)) : logs;
  }, [filter, logs]);
  const unread = useMemo(
    () => follow ? 0 : matches.reduce((n, e) => n + Number(e.seq > pausedAt), 0),
    [follow, matches, pausedAt],
  );
  const end = matches.length - unread;
  const start = Math.max(0, end - count);

  const rows = useVirtualizer({
    count: end - start,
    getScrollElement: () => viewport.current,
    getItemKey: useCallback((index: number) => matches[start + index].event_id, [matches, start]),
    estimateSize: () => 24,
    overscan: 8,
    anchorTo: follow ? "start" : "end",
  });

  const totalSize = rows.getTotalSize();
  const lastTop = useRef(0);

  function pause() {
    if (!follow) return;
    setPausedAt(logs.at(-1)?.seq ?? 0);
    setFollow(false);
  }
  function resume() {
    setCount(pageSize);
    setFollow(true);
  }
  useLayoutEffect(() => {
    const node = viewport.current;
    if (node && visible && follow) {
      node.scrollTop = node.scrollHeight;
      lastTop.current = node.scrollTop;
    }
  }, [matches, visible, follow, count, totalSize, rows.scrollRect?.height]);

  async function copy() {
    try {
      await navigator.clipboard.writeText(
        matches.map((e, index) => "[" + (index + 1) + "] " + e.timestamp + " " +
          (raw ? (e.payload.channel ?? "system") + " " + e.payload.message : logMessage(e.payload))).join("\n"),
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
      {start > 0 && (
        <div className="flex shrink-0 flex-wrap gap-x-4 gap-y-1 px-3 pb-1 text-xs text-indigo-300">
          <button className="hover:underline" onClick={() => {
            pause();
            setCount((v) => v + pageSize);
          }}>
            加载更早的日志（还有 {start} 条）
          </button>
          {start > pageSize && (
            <button className="hover:underline" onClick={() => {
              pause();
              setCount(Infinity);
            }}>
              展开全部
            </button>
          )}
        </div>
      )}
      <div
        ref={viewport}
        tabIndex={0}
        aria-label="终端日志"
        className="min-h-0 flex-1 overflow-auto overscroll-contain px-3 font-mono text-xs leading-5 tabular-nums [overflow-anchor:none]"
        onScroll={(e) => {
          const node = e.currentTarget;
          if (visible && follow && node.scrollTop < lastTop.current &&
              node.scrollHeight - node.scrollTop - node.clientHeight > 20) pause();
          lastTop.current = node.scrollTop;
        }}
      >
        <div className="relative" style={{ height: totalSize }}>
          {rows.getVirtualItems().map((row) => {
            const event = matches[start + row.index];
            return (
              <div
                key={row.key}
                ref={rows.measureElement}
                data-index={row.index}
                className="absolute left-0 top-0 flex w-full items-start gap-3 py-0.5 hover:bg-white/5"
                style={{ transform: `translateY(${row.start}px)` }}
              >
                <span className="min-w-8 shrink-0 select-none border-r border-border pr-2 text-right text-ink-muted">
                  {start + row.index + 1}
                </span>
                <time
                  className="hidden shrink-0 text-ink-secondary @min-[520px]/task:inline"
                  dateTime={event.timestamp}
                >
                  {clock.format(new Date(event.timestamp))}
                </time>
                {raw && <span className="hidden w-12 shrink-0 text-ink-secondary @min-[650px]/task:inline">{event.payload.channel ?? "system"}</span>}
                <span
                  title={event.payload.channel === "system" ? event.payload.message : undefined}
                  className={
                    "min-w-0 whitespace-pre-wrap [overflow-wrap:anywhere] " +
                    (event.payload.channel === "stderr"
                      ? "text-rose-300"
                      : event.payload.channel === "system"
                        ? "text-indigo-200"
                        : "text-ink")
                  }
                >
                  {raw ? event.payload.message : logMessage(event.payload)}
                </span>
              </div>
            );
          })}
        </div>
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
