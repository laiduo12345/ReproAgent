import { useEffect, useRef, useState } from "react";
import {
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { useOutletContext } from "react-router-dom";
import { api, isMock } from "../api/client";
import { mergeEvents, type Schema, type TaskEvent } from "../api/contracts";
import { isDemoFlow } from "../api/demo";
import { preview } from "../api/preview";
import {
  Button,
  CodeDiffViewer,
  ErrorNotice,
  Panel,
  TerminalLogViewer,
} from "../components";
import { Notice, useRefresh } from "./shared";

export function M1Execution() {
  const task = useOutletContext<Schema["TaskDetail"]>(),
    { id } = task,
    client = useQueryClient(),
    refresh = useRefresh(id);
  const [live, setLive] = useState<TaskEvent[]>([]),
    [connection, setConnection] = useState("连接中"),
    [generation, reconnect] = useState(0);
  const lastSeq = useRef(0);
  const history = useInfiniteQuery({
    queryKey: ["events", id],
    queryFn: ({ pageParam }) => api.events(id, pageParam),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (page) => page.next_cursor ?? undefined,
  });
  const progress = useQuery({
    queryKey: ["progress", id],
    queryFn: () => api.progress(id),
    refetchInterval: 5000,
  });
  const telemetry = useQuery({
    queryKey: ["telemetry", id],
    queryFn: () => preview.telemetry(id),
    enabled: isMock && Boolean(task.latest_run_id),
    refetchInterval: 2000,
  });
  const control = useMutation({
    mutationFn: (action: "pause" | "resume" | "cancel") =>
      preview.control(id, action, task.revision),
    onSuccess: async (updated) => {
      await refresh(updated, false);
      reconnect((value) => value + 1);
    },
    onError: () => refresh(undefined, false),
  });
  const complete = useMutation({
    mutationFn: () => api.advanceDemo(id, "complete", task.revision),
    onSuccess: (updated) => refresh(updated),
  });
  const historyReady = history.isSuccess;
  useEffect(() => {
    setLive([]);
    lastSeq.current = 0;
  }, [id]);
  useEffect(() => {
    if (!historyReady || !task.latest_run_id) return;
    const source = new EventSource(api.eventStreamUrl(id, lastSeq.current));
    source.onopen = () => setConnection("已连接");
    source.onmessage = (event) => {
      try {
        const item = JSON.parse(event.data) as TaskEvent;
        lastSeq.current = Math.max(lastSeq.current, item.seq);
        setLive((previous) => mergeEvents(previous, [item]));
        if (item.type === "execution.stage_changed")
          void client.invalidateQueries({ queryKey: ["progress", id] });
        if (item.type === "task.status_changed" || item.type === "report.ready")
          void client.invalidateQueries({ queryKey: ["task", id] });
        if (item.type === "execution.stage_changed")
          void client.invalidateQueries({ queryKey: ["telemetry", id] });
      } catch {
        setConnection("事件解析失败，请重新连接");
        source.close();
      }
    };
    source.addEventListener("demo-end", () => {
      source.close();
      setConnection("演示事件已播放完毕");
    });
    source.onerror = () =>
      setConnection(
        source.readyState === EventSource.CLOSED ? "连接失败" : "等待重连",
      );
    return () => source.close();
  }, [id, historyReady, task.latest_run_id, client, generation]);
  const all = mergeEvents(
    history.data?.pages.flatMap((page) => page.items) ?? [],
    live,
  );
  const logs = all
    .filter(
      (event): event is Extract<TaskEvent, { type: "log" }> =>
        event.type === "log",
    )
    .filter((event) => event.run_id === task.latest_run_id);
  const stages = [
    ["environment_setup", "环境准备"],
    ["baseline_reproduction", "基线复现"],
    ["solution_execution", "方案执行"],
    ["independent_verification", "独立验证"],
  ] as const;
  const current = stages.findIndex(([key]) => key === progress.data?.stage);
  const canControl = ["EXECUTING", "PAUSED"].includes(task.status),
    sample = telemetry.data;
  return (
    <div className="space-y-4">
      {isMock && (
        <Notice>
          Mock 实验监控：日志、资源和补丁均为样例，不代表本机 Docker 正在运行。
        </Notice>
      )}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p role="status" className="text-xs text-ink-secondary">
          事件流：{connection} · Run {task.latest_run_id ?? "尚未创建"}
        </p>
        <div className="flex flex-wrap gap-2">
          <Button
            disabled={!task.latest_run_id}
            onClick={() => reconnect((value) => value + 1)}
          >
            重新连接事件流
          </Button>
          <Button
            disabled={!isMock || !canControl || control.isPending}
            onClick={() =>
              control.mutate(task.status === "PAUSED" ? "resume" : "pause")
            }
          >
            {task.status === "PAUSED" ? "恢复实验" : "暂停实验"}
          </Button>
          <Button
            variant="danger"
            disabled={!isMock || !canControl || control.isPending}
            onClick={() => control.mutate("cancel")}
          >
            取消实验
          </Button>
        </div>
      </div>
      {!isMock && (
        <Notice>
          事件流、历史和运行阶段已按正式契约接入；暂停／取消、Diff
          和资源遥测的接口尚待 Part 2 定义。
        </Notice>
      )}
      <ol className="grid grid-cols-2 gap-2 lg:grid-cols-4">
        {stages.map(([key, label], index) => (
          <li
            key={key}
            aria-current={index === current ? "step" : undefined}
            className={`rounded-lg border p-3 text-sm ${index === current ? "border-indigo-400 bg-indigo-500/10" : "border-border bg-surface"}`}
          >
            {index + 1}. {label}
            <p className="text-xs text-ink-muted">
              {current < 0
                ? "未开始"
                : index < current
                  ? "已完成"
                  : index === current
                    ? task.status === "PAUSED"
                      ? "已暂停"
                      : task.status === "CANCELLED"
                        ? "已取消"
                        : progress.data?.status === "FINISHED"
                          ? "已完成"
                          : "当前阶段"
                    : "待执行"}
            </p>
          </li>
        ))}
      </ol>
      {[control, complete, progress, telemetry].map(
        (query, index) =>
          query.isError && (
            <ErrorNotice key={index} message={query.error.message} />
          ),
      )}
      <div className="grid min-w-0 gap-4 xl:grid-cols-[1.3fr_1fr_0.7fr]">
        <div className="min-w-0">
          {history.isError && (
            <ErrorNotice
              message={history.error.message}
              retry={() => void history.refetch()}
            />
          )}
          <TerminalLogViewer
            lines={logs.map(
              (event) => `[${event.seq}] ${event.payload.message}`,
            )}
            statusText={connection}
            isLive={connection === "已连接"}
            footer={
              history.hasNextPage && (
                <Button
                  disabled={history.isFetchingNextPage}
                  onClick={() => void history.fetchNextPage()}
                >
                  {history.isFetchingNextPage ? "加载中…" : "加载下一页历史"}
                </Button>
              )
            }
          />
        </div>
        <Panel
          title="工作区改动"
          subtitle={isMock ? "随演示阶段同步" : "Diff 接口待接入"}
        >
          <CodeDiffViewer diff={sample?.diff ?? ""} />
        </Panel>
        <Panel
          title="资源与预算"
          subtitle={isMock ? "固定演示遥测，不是实际采样" : "待真实资源契约"}
        >
          <dl className="space-y-3 text-xs">
            {[
              ["CPU", sample ? `${sample.cpu_percent}%` : "待接入"],
              [
                "内存",
                sample
                  ? `${Math.round(sample.memory_bytes / 1048576)} / ${Math.round(sample.memory_limit_bytes / 1048576)} MiB`
                  : "待接入",
              ],
              [
                "剩余时限",
                sample ? `${sample.remaining_ms / 1000} 秒` : "待接入",
              ],
              [
                "Token",
                sample ? `${sample.tokens} / ${sample.token_limit}` : "待接入",
              ],
              [
                "Worker 心跳",
                sample
                  ? new Date(sample.heartbeat_at).toLocaleString("zh-CN")
                  : "待接入",
              ],
            ].map(([label, value]) => (
              <div key={label}>
                <dt className="text-ink-muted">{label}</dt>
                <dd className="break-words font-mono text-ink">{value}</dd>
              </div>
            ))}
          </dl>
        </Panel>
      </div>
      {isMock && isDemoFlow(id) && task.status === "EXECUTING" && (
        <Button onClick={() => complete.mutate()} disabled={complete.isPending}>
          完成演示实验并查看报告
        </Button>
      )}
    </div>
  );
}
