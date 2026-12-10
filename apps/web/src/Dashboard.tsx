import { useQuery } from "@tanstack/react-query";
import {
  Activity,
  AlertTriangle,
  ArrowRight,
  Box,
  Clock,
  MessageSquarePlus,
  Plus,
  RefreshCw,
  Search,
} from "lucide-react";
import { Link, useNavigate } from "react-router-dom";
import { api, isMock } from "./api/client";
import type { TaskStatus } from "./api/contracts";
import { taskActionLabel, taskPath } from "./api/task-navigation";
import {
  Button,
  EmptyState,
  ErrorNotice,
  Panel,
  Skeleton,
  StatusBadge,
  statusLabels,
  waitingReasonLabels,
} from "./components";
import { useWorkspace } from "./store";

export function Dashboard({
  onOpenManualCreate,
  onStartNewChat,
}: {
  onOpenManualCreate: () => void;
  onStartNewChat: () => void;
}) {
  const navigate = useNavigate();
  const { search, status, setSearch, setStatus } = useWorkspace();
  const tasks = useQuery({
    queryKey: ["tasks", search.trim(), status],
    queryFn: () => api.tasks(search, status),
    retry: false,
    refetchInterval: 15000,
  });
  const summary = useQuery({
    queryKey: ["dashboard"],
    queryFn: api.dashboard,
    retry: false,
    refetchInterval: 15000,
  });
  const totals = summary.isSuccess ? summary.data : undefined;
  const items = tasks.data ?? [];
  const hasFilters = Boolean(search.trim() || status);
  const refresh = () => {
    void tasks.refetch();
    void summary.refetch();
  };
  const cards = [
    {
      label: "待确认",
      value: totals?.waiting_confirmation,
      note: "等待审阅目标或方案",
      Icon: AlertTriangle,
      tone: "text-amber-300",
    },
    {
      label: "执行中",
      value: totals?.executing,
      note: "准备环境或正在运行",
      Icon: Activity,
      tone: "text-indigo-300",
    },
    {
      label: "排队中",
      value: totals?.queued,
      note: "等待分配运行资源",
      Icon: Clock,
      tone: "text-ink-secondary",
    },
    {
      label: "沙箱占用",
      value: totals
        ? `${totals.sandbox_usage.used} / ${totals.sandbox_usage.capacity}`
        : undefined,
      note: "已占用 / 总容量",
      Icon: Box,
      tone: "text-emerald-300",
    },
  ];

  return (
    <div className="space-y-6">
      <header className="flex flex-wrap items-start justify-between gap-4">
        <div className="min-w-0">
          <div className="mb-1 flex items-center gap-2">
            <span className="font-mono text-[11px] uppercase tracking-wider text-indigo-400">
              Overview
            </span>
            {isMock && (
              <span className="rounded-full border border-indigo-400/25 bg-indigo-500/10 px-2 py-0.5 text-[10px] text-indigo-300">
                Mock 演示模式
              </span>
            )}
          </div>
          <h1 className="text-2xl font-semibold tracking-tight text-ink">
            任务总览
          </h1>
          <p className="mt-1 text-[13px] text-ink-secondary">
            查看实验进展，优先处理等待你确认的目标和方案。
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button variant="secondary" onClick={onOpenManualCreate}>
            <Plus className="h-4 w-4" aria-hidden="true" />
            传统表单新建
          </Button>
          <Button
            variant="primary"
            onClick={() => {
              onStartNewChat();
              navigate("/");
            }}
          >
            <MessageSquarePlus className="h-4 w-4" aria-hidden="true" />与 Agent
            对话建单
          </Button>
        </div>
      </header>

      <section aria-label="任务统计" className="space-y-3">
        <div
          className="grid grid-cols-2 gap-3 lg:grid-cols-4"
          aria-busy={summary.isPending}
        >
          {cards.map(({ label, value, note, Icon, tone }) => (
            <div
              key={label}
              className="min-w-0 rounded-xl border border-border bg-surface p-4"
            >
              <div className="flex items-center justify-between gap-2">
                <h2 className="text-xs font-medium text-ink-secondary">
                  {label}
                </h2>
                <Icon
                  className={`h-4 w-4 shrink-0 ${tone}`}
                  aria-hidden="true"
                />
              </div>
              <p className={`mt-3 text-3xl font-semibold tabular-nums ${tone}`}>
                {value ?? "—"}
              </p>
              <p className="mt-2 text-[11px] text-ink-muted">{note}</p>
            </div>
          ))}
        </div>
        {summary.isPending && (
          <p role="status" className="text-xs text-ink-muted">
            正在加载统计…
          </p>
        )}
        {summary.isError && (
          <ErrorNotice
            message={`统计读取失败：${summary.error.message}`}
            retry={() => void summary.refetch()}
          />
        )}
      </section>

      <section aria-label="任务列表">
        <Panel
          title="近期任务"
          subtitle="统计涵盖全部任务，列表按下方条件筛选"
          accentBar
          noPadding
          headerRight={
            <Button
              size="sm"
              disabled={tasks.isFetching || summary.isFetching}
              onClick={refresh}
            >
              <RefreshCw
                className={`h-3.5 w-3.5 ${tasks.isFetching || summary.isFetching ? "animate-spin" : ""}`}
                aria-hidden="true"
              />
              刷新
            </Button>
          }
        >
          <div className="flex flex-col gap-3 border-b border-border p-4 sm:flex-row sm:items-end">
            <label className="block min-w-0 flex-1 space-y-1.5 text-xs text-ink-secondary">
              <span>搜索任务</span>
              <div className="relative">
                <Search
                  className="pointer-events-none absolute left-3 top-2.5 h-3.5 w-3.5 text-ink-muted"
                  aria-hidden="true"
                />
                <input
                  className="h-9 w-full rounded-lg border border-border-strong bg-elevated pl-9 pr-3 text-sm text-ink placeholder:text-ink-muted"
                  placeholder="任务编号或名称"
                  value={search}
                  onChange={(event) => setSearch(event.target.value)}
                />
              </div>
            </label>
            <label className="block space-y-1.5 text-xs text-ink-secondary sm:w-40">
              <span>筛选任务状态</span>
              <select
                className="h-9 w-full rounded-lg border border-border-strong bg-elevated px-3 text-sm text-ink"
                value={status}
                onChange={(event) =>
                  setStatus(event.target.value as TaskStatus | "")
                }
              >
                <option value="">全部状态</option>
                {(Object.keys(statusLabels) as TaskStatus[]).map((value) => (
                  <option key={value} value={value}>
                    {statusLabels[value]}
                  </option>
                ))}
              </select>
            </label>
            {hasFilters && (
              <Button
                size="md"
                onClick={() => {
                  setSearch("");
                  setStatus("");
                }}
              >
                清除筛选
              </Button>
            )}
          </div>
          {tasks.isPending ? (
            <div className="p-4">
              <Skeleton />
            </div>
          ) : tasks.isError ? (
            <div className="p-4">
              <ErrorNotice
                message={`任务读取失败：${tasks.error.message}`}
                retry={() => void tasks.refetch()}
              />
            </div>
          ) : items.length === 0 ? (
            <div className="p-4">
              <EmptyState title={hasFilters ? "没有匹配的任务" : "还没有任务"}>
                {hasFilters
                  ? "换个关键词或清除筛选条件。"
                  : "从上方的表单或 Agent 对话创建第一项任务。"}
              </EmptyState>
            </div>
          ) : (
            <div>
              <p
                role="status"
                className="border-b border-border px-4 py-2 text-xs text-ink-muted"
              >
                共 {items.length} 项匹配任务
                {tasks.isFetching ? " · 正在更新…" : ""}
              </p>
              <table
                aria-label="近期任务"
                className="block w-full border-collapse text-left text-[13px] md:table"
              >
                <thead className="hidden bg-[#0E121A] text-[11px] text-ink-muted md:table-header-group">
                  <tr>
                    <th scope="col" className="px-4 py-3">
                      任务
                    </th>
                    <th scope="col" className="hidden px-4 py-3 xl:table-cell">
                      编号
                    </th>
                    <th scope="col" className="px-4 py-3">
                      状态
                    </th>
                    <th scope="col" className="hidden px-4 py-3 lg:table-cell">
                      最近更新
                    </th>
                    <th scope="col" className="px-4 py-3 text-right">
                      操作
                    </th>
                  </tr>
                </thead>
                <tbody className="block md:table-row-group">
                  {items.map((task) => {
                    const review =
                      task.waiting_reason === "confirm_goal" ||
                      task.waiting_reason === "confirm_package";
                    return (
                      <tr
                        key={task.id}
                        className={`grid grid-cols-[minmax(0,1fr)_auto] items-center gap-x-3 border-t border-border p-4 transition-colors hover:bg-hover md:table-row md:p-0 ${review ? "bg-amber-500/5" : ""}`}
                      >
                        <td className="col-span-2 min-w-0 pb-3 md:max-w-80 md:px-4 md:py-4">
                          <Link
                            to={taskPath(task)}
                            className="break-words font-medium text-ink hover:text-indigo-300"
                          >
                            {task.title}
                          </Link>
                          <p className="mt-1 break-all font-mono text-[11px] text-ink-muted xl:hidden">
                            {task.id}
                          </p>
                          {task.waiting_reason && (
                            <p className="mt-1 text-xs text-amber-300">
                              {waitingReasonLabels[task.waiting_reason]}
                            </p>
                          )}
                        </td>
                        <td className="hidden break-all px-4 py-4 font-mono text-[11px] text-ink-secondary xl:table-cell">
                          {task.id}
                        </td>
                        <td className="md:px-4 md:py-4">
                          <StatusBadge status={task.status} />
                        </td>
                        <td className="hidden whitespace-nowrap px-4 py-4 font-mono text-xs text-ink-muted lg:table-cell">
                          <time dateTime={task.updated_at}>
                            {new Date(task.updated_at).toLocaleString("zh-CN", {
                              month: "2-digit",
                              day: "2-digit",
                              hour: "2-digit",
                              minute: "2-digit",
                            })}
                          </time>
                        </td>
                        <td className="text-right md:px-4 md:py-4">
                          <Link
                            to={taskPath(task)}
                            className={`inline-flex items-center gap-1 whitespace-nowrap rounded-lg border px-3 py-2 text-xs font-medium transition-colors ${review ? "border-amber-400/40 bg-amber-500/10 text-amber-200 hover:bg-amber-500/20" : "border-border-strong bg-elevated text-ink-secondary hover:border-indigo-400/40 hover:text-ink"}`}
                          >
                            {taskActionLabel(task)}
                            <ArrowRight
                              className="h-3 w-3"
                              aria-hidden="true"
                            />
                          </Link>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </Panel>
      </section>
    </div>
  );
}
