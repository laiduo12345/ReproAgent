import {
  useInfiniteQuery,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { Cpu, FileCode2, Pause, Square } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { api, ApiRequestError } from "./api/client";
import { mergeEvents, type Schema, type TaskEvent } from "./api/contracts";
import { reportPatches, type RunPatch } from "./api/execution-artifacts";
import {
  Button,
  CodeDiffViewer,
  EmptyState,
  ErrorNotice,
  Panel,
  Skeleton,
  StatusBadge,
  TerminalLogViewer,
} from "./components";

const stages = [
  ["environment_setup", "环境准备"],
  ["baseline_reproduction", "基线复现"],
  ["solution_execution", "方案执行"],
  ["independent_verification", "独立验证"],
] as const;
const runLabels: Record<Schema["RunStatus"], string> = {
  QUEUED: "排队中",
  PROVISIONING: "准备中",
  RUNNING: "运行中",
  FINISHED: "已结束",
  FAILED: "失败",
  CANCELLED: "已取消",
};

export function ExecutionMonitor({ taskId }: { taskId: string }) {
  const client = useQueryClient();
  const task = useQuery({
    queryKey: ["task", taskId],
    queryFn: () => api.task(taskId),
    retry: false,
  });
  const progress = useQuery({
    queryKey: ["progress", taskId],
    queryFn: () => api.progress(taskId),
    retry: false,
  });
  const history = useInfiniteQuery({
    queryKey: ["events", taskId],
    queryFn: ({ pageParam }) => api.events(taskId, pageParam, 50),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (page) => page.next_cursor ?? undefined,
    retry: false,
  });
  const [live, setLive] = useState<TaskEvent[]>([]);
  const [connection, setConnection] = useState("等待历史记录");
  const [streamError, setStreamError] = useState("");
  const [reconnect, setReconnect] = useState(0);
  const lastSeq = useRef(0);
  const streamStarted = useRef(false);
  const [streamEnded, setStreamEnded] = useState(false);
  const terminal =
    !!task.data &&
    ["COMPLETED", "FAILED", "CANCELLED"].includes(task.data.status);
  const runId = task.data?.latest_run_id ?? progress.data?.run_id;
  const historyEnded =
    terminal &&
    !!history.data?.pages.some((page) =>
      page.items.some(
        (event) =>
          event.type === "task.status_changed" &&
          (!event.run_id || event.run_id === runId) &&
          ["COMPLETED", "FAILED", "CANCELLED"].includes(event.payload.status),
      ),
    );
  const stopStream =
    streamEnded || historyEnded || (terminal && !streamStarted.current);
  // Freeze the initial replay cursor; later history pages must not reopen SSE.
  const initialSeq = useRef<number | null>(null);
  if (initialSeq.current === null && history.isSuccess)
    initialSeq.current = history.data.pages[0].items.at(-1)?.seq ?? 0;
  if (initialSeq.current === null && history.isError) initialSeq.current = 0;
  const afterSeq = initialSeq.current;
  useEffect(() => {
    if (!task.data || afterSeq === null || stopStream) return;
    streamStarted.current = true;
    setConnection("连接中");
    setStreamError("");
    const source = new EventSource(
      api.eventStreamUrl(taskId, Math.max(afterSeq, lastSeq.current)),
    );
    source.onopen = () => {
      setConnection("已连接");
      // A resumed stream can be quiet; still reconcile the current run state.
      void client.invalidateQueries({ queryKey: ["task", taskId] });
      void client.invalidateQueries({ queryKey: ["progress", taskId] });
    };
    source.onmessage = (message) => {
      try {
        const event: TaskEvent = JSON.parse(message.data);
        if (
          event.task_id !== taskId ||
          typeof event.event_id !== "string" ||
          !Number.isSafeInteger(event.seq) ||
          event.seq < 1 ||
          !event.payload ||
          (event.type === "log" && typeof event.payload.message !== "string")
        )
          throw new Error("事件内容与当前任务不匹配。");
        lastSeq.current = Math.max(lastSeq.current, event.seq);
        setLive((current) => mergeEvents(current, [event]));
        if (
          event.type === "task.status_changed" &&
          (!event.run_id || event.run_id === runId) &&
          ["COMPLETED", "FAILED", "CANCELLED"].includes(event.payload.status)
        ) {
          setStreamEnded(true);
          source.close();
        }
        if (
          [
            "execution.stage_changed",
            "task.status_changed",
            "report.ready",
          ].includes(event.type)
        ) {
          void client.invalidateQueries({ queryKey: ["progress", taskId] });
          void client.invalidateQueries({ queryKey: ["task", taskId] });
          void client.invalidateQueries({ queryKey: ["tasks"] });
          void client.invalidateQueries({ queryKey: ["dashboard"] });
          if (event.type === "report.ready")
            void client.invalidateQueries({
              queryKey: ["report", taskId, event.run_id],
            });
        }
      } catch {
        setStreamError("收到无法解析的事件，日志流已停止。请重连继续读取。");
        setConnection("事件解析失败");
        source.close();
      }
    };
    source.onerror = () =>
      setConnection(
        source.readyState === EventSource.CLOSED
          ? "连接已关闭，请重连"
          : "连接中断，等待自动重连",
      );
    return () => source.close();
  }, [afterSeq, client, reconnect, taskId, stopStream, !!task.data, runId]);

  const events = mergeEvents(
    history.data?.pages.flatMap((page) => page.items) ?? [],
    live,
  );
  const runProgress = progress.data?.run_id === runId ? progress.data : null;
  const runEvents = events.filter((event) => event.run_id === runId);
  const latest = runEvents.at(-1);
  const ready =
    runEvents.some((event) => event.type === "report.ready") || terminal;
  const report = useQuery({
    queryKey: ["report", taskId, runId],
    enabled: !!runId && ready,
    retry: false,
    queryFn: async () => {
      try {
        return await api.report(taskId, runId!);
      } catch (error) {
        if (error instanceof ApiRequestError && error.status === 404)
          return null;
        throw error;
      }
    },
  });

  if (task.isPending) return <Skeleton />;
  if (task.isError)
    return (
      <ErrorNotice
        message={task.error.message}
        retry={() => void task.refetch()}
      />
    );
  return (
    <div className="space-y-5">
      <div className="flex flex-wrap items-center justify-between gap-3 text-xs text-[#A1A9BC]">
        <StatusBadge status={task.data.status} />
        <div className="flex flex-wrap gap-2">
          <Button
            size="sm"
            onClick={() => {
              void task.refetch();
              void progress.refetch();
              void history.refetch();
              if (runId && ready) void report.refetch();
            }}
          >
            刷新运行状态
          </Button>
          <Button size="sm" disabled title="M2 接入真实暂停/恢复控制">
            <Pause className="h-3.5 w-3.5" />
            暂停 / 恢复（M2）
          </Button>
          <Button size="sm" disabled title="M2 接入真实取消控制">
            <Square className="h-3.5 w-3.5" />
            取消（M2）
          </Button>
        </div>
      </div>
      <div
        aria-label="执行阶段"
        className="grid grid-cols-2 gap-2 rounded-xl border border-[#1F2533] bg-[#11151E] p-2 lg:grid-cols-4"
      >
        {stages.map(([stage, label], index) => {
          const active = runProgress?.stage === stage;
          const seen = runEvents.some(
            (event) =>
              event.type === "execution.stage_changed" &&
              event.payload.stage === stage,
          );
          return (
            <div
              key={stage}
              aria-current={active ? "step" : undefined}
              className={`rounded-lg border p-3 text-xs ${active ? "border-indigo-400/50 bg-indigo-500/12 text-[#F3F4F6]" : "border-transparent bg-[#0D1017] text-[#8B94A8]"}`}
            >
              <span className="mr-2 font-mono">0{index + 1}</span>
              {label}
              <p className="mt-2">
                {active && runProgress
                  ? runLabels[runProgress.status]
                  : seen
                    ? "已进入过"
                    : "尚无阶段记录"}
              </p>
            </div>
          );
        })}
      </div>
      <p className="text-xs text-[#8B94A8]">
        阶段记录表示执行进度；是否验证通过以最终报告为准。
      </p>
      {progress.isError && (
        <ErrorNotice
          message={progress.error.message}
          retry={() => void progress.refetch()}
        />
      )}
      <div className="grid grid-cols-1 items-start gap-5 xl:grid-cols-[1.35fr_1fr_0.72fr]">
        <div className="min-w-0 space-y-3">
          {history.isPending && <Skeleton />}
          {history.isError && (
            <ErrorNotice
              message={history.error.message}
              retry={() => void history.refetch()}
            />
          )}
          {streamError && <ErrorNotice message={streamError} />}
          <TerminalLogViewer
            lines={runEvents
              .filter((event) => event.type === "log")
              .map((event) => `[${event.seq}] ${event.payload.message}`)}
            statusText={
              terminal
                ? stopStream
                  ? "运行已结束 · 历史日志"
                  : "运行结束 · 正在补齐日志"
                : `事件流：${connection}`
            }
            isLive={!stopStream && connection === "已连接"}
            footer={
              <>
                {history.hasNextPage && (
                  <Button
                    size="sm"
                    disabled={history.isFetchingNextPage}
                    onClick={() => void history.fetchNextPage()}
                  >
                    加载下一页历史
                  </Button>
                )}
                {!stopStream && (
                  <Button
                    size="sm"
                    onClick={() => setReconnect((count) => count + 1)}
                  >
                    重新连接日志流
                  </Button>
                )}
              </>
            }
          />
          {!runId && (
            <EmptyState title="任务尚无执行运行">
              确认研究资料包后，运行记录将在这里显示。
            </EmptyState>
          )}
        </div>
        <Panel
          title="工作区改动"
          subtitle="读取已发布报告中的实际补丁"
          icon={<FileCode2 className="h-4 w-4" />}
        >
          {report.isError ? (
            <ErrorNotice
              message={report.error.message}
              retry={() => void report.refetch()}
            />
          ) : report.isFetching ? (
            <Skeleton />
          ) : report.data && runId ? (
            <RunPatches
              taskId={taskId}
              runId={runId}
              report={report.data.report}
            />
          ) : (
            <EmptyState title="尚无已发布补丁">
              当前接口在报告发布后提供补丁引用，运行过程中未提供差异快照。这里不会展示示例改动。
            </EmptyState>
          )}
        </Panel>
        <Panel
          title="资源与租约"
          subtitle="进度与事件记录"
          accentBar
          icon={<Cpu className="h-4 w-4" />}
        >
          <dl className="space-y-3 break-words text-xs text-[#D4DCEB]">
            {[
              ["运行编号", runId ?? "尚未创建"],
              [
                "运行状态",
                runProgress
                  ? runLabels[runProgress.status]
                  : progress.isPending
                    ? "加载中"
                    : "尚无进度记录",
              ],
              [
                "当前阶段",
                stages.find(([stage]) => stage === runProgress?.stage)?.[1] ??
                  "尚未进入阶段",
              ],
              ["最新事件序号", latest ? String(latest.seq) : "暂无记录"],
              [
                "最新事件时间",
                latest
                  ? new Date(latest.timestamp).toLocaleString()
                  : "暂无记录",
              ],
            ].map(([label, value]) => (
              <div key={label} className="space-y-1">
                <dt className="text-[#8B94A8]">{label}</dt>
                <dd className="break-all">{value}</dd>
              </div>
            ))}
          </dl>
          <dl className="mt-4 space-y-2 border-t border-[#22293A] pt-4 text-xs text-[#8B94A8]">
            {[
              "CPU 使用量",
              "内存占用",
              "Token 用量",
              "剩余时限",
              "Worker 心跳",
              "租约到期",
            ].map((label) => (
              <div key={label} className="flex justify-between gap-2">
                <dt>{label}</dt>
                <dd>待接入</dd>
              </div>
            ))}
          </dl>
          <p className="mt-3 text-xs leading-relaxed text-[#8B94A8]">
            后端尚未提供以上资源与租约指标，最新事件时间不代表 Worker 心跳。
          </p>
          {terminal && runId && (
            <Link
              className="mt-4 block text-sm text-indigo-300 underline"
              to={`/tasks/${encodeURIComponent(taskId)}/report`}
            >
              查看最终报告
            </Link>
          )}
        </Panel>
      </div>
    </div>
  );
}

function RunPatches({
  taskId,
  runId,
  report,
}: {
  taskId: string;
  runId: string;
  report: Schema["ArtifactRef"];
}) {
  const patches = useQuery({
    queryKey: ["run-patches", taskId, runId, report.artifact_id],
    retry: false,
    queryFn: async ({ signal }) =>
      reportPatches(
        await api.artifactText(taskId, report, signal),
        taskId,
        runId,
      ),
  });
  const [selected, setSelected] = useState<string | null>(null);
  const patch =
    patches.data?.find((item) => item.attemptId === selected) ??
    patches.data?.[0];
  return (
    <div className="space-y-3">
      <a
        className="text-xs text-indigo-300 underline"
        href={`/api/tasks/${encodeURIComponent(taskId)}/artifacts/${encodeURIComponent(report.artifact_id)}`}
      >
        下载补丁索引所用的原始报告
      </a>
      {patches.isPending && <Skeleton />}
      {patches.isError && (
        <ErrorNotice
          message={patches.error.message}
          retry={() => void patches.refetch()}
        />
      )}
      {patches.data?.length === 0 && (
        <EmptyState title="本次运行未产出补丁">
          报告中的方案执行记录没有补丁引用。
        </EmptyState>
      )}
      {patches.data && patches.data.length > 1 && (
        <label className="block text-xs text-[#A1A9BC]">
          选择方案执行的补丁
          <select
            className="mt-2 w-full min-w-0 rounded border border-[#30394D] bg-[#151A25] p-2"
            value={patch?.attemptId}
            onChange={(event) => setSelected(event.target.value)}
          >
            {patches.data.map((item) => (
              <option key={item.attemptId} value={item.attemptId}>
                {item.candidateId} · {item.attemptId}
              </option>
            ))}
          </select>
        </label>
      )}
      {patch && (
        <PatchPreview
          key={patch.artifact.artifact_id}
          taskId={taskId}
          patch={patch}
        />
      )}
    </div>
  );
}

function PatchPreview({ taskId, patch }: { taskId: string; patch: RunPatch }) {
  const query = useQuery({
    queryKey: ["patch", taskId, patch.artifact.artifact_id],
    retry: false,
    queryFn: ({ signal }) => api.artifactText(taskId, patch.artifact, signal),
  });
  return (
    <div className="min-w-0 space-y-3">
      <p className="break-all text-xs text-[#A1A9BC]">
        方案 {patch.candidateId} · 执行 {patch.attemptId}
      </p>
      <a
        className="text-xs text-indigo-300 underline"
        href={`/api/tasks/${encodeURIComponent(taskId)}/artifacts/${encodeURIComponent(patch.artifact.artifact_id)}`}
      >
        下载原始补丁
      </a>
      <p className="break-all font-mono text-[10px] text-[#8B94A8]">
        SHA-256 {patch.artifact.sha256}
      </p>
      {query.isPending && <Skeleton />}
      {query.isError && (
        <ErrorNotice
          message={query.error.message}
          retry={() => void query.refetch()}
        />
      )}
      {query.data !== undefined &&
        (query.data.trim() ? (
          /^(diff --git |--- |@@ )/m.test(query.data) ? (
            <CodeDiffViewer diff={query.data} />
          ) : (
            <div>
              <p className="mb-2 text-xs text-[#A1A9BC]">
                工件未包含可识别的 Unified Diff，按原文展示。
              </p>
              <pre className="overflow-x-auto text-xs text-[#D4DCEB]">
                {query.data}
              </pre>
            </div>
          )
        ) : (
          <EmptyState title="补丁内容为空" />
        ))}
    </div>
  );
}
