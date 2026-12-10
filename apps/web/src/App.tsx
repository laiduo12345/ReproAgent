import {
keepPreviousData,
useMutation,
useQuery,
useQueryClient
} from "@tanstack/react-query";
import {
Activity,
AlertTriangle,
ArrowLeft,
ArrowRight,
BookOpen,
Bot,
Box,
Clock,
FileCheck2,
FlaskConical,
KeyRound,
LayoutGrid,
Lock,
MessageSquare,
MessageSquarePlus,
Play,
Plus,
Search,
ShieldAlert,
SlidersHorizontal,
Sparkles,
Terminal
} from "lucide-react";
import { useEffect,useRef,useState } from "react";
import {
Link,
NavLink,
Navigate,
Outlet,
Route,
Routes,
useLocation,
useNavigate,
useParams
} from "react-router-dom";
import { api,isMock } from "./api/client";
import {
type Schema,
type TaskStatus
} from "./api/contracts";
import { demoActions,isDemoFlow,type DemoAction } from "./api/demo";
import {
Button,
EmptyState,
ErrorNotice,
Panel,
Skeleton,
StatusBadge,
statusLabels,
statusTone,
waitingReasonLabels
} from "./components";
import { HomeChat,ManualOrchestratorModal } from "./HomeChat";
import { M1Chat } from "./m1/Chat";
import { M1Execution } from "./m1/Execution";
import { M1Report } from "./m1/Report";
import { M1Research } from "./m1/Research";
import { useWorkspace } from "./store";

export function taskPath(task: Schema["TaskSummary"]) {
  const stage =
    task.status === "COMPLETED"
      ? "report"
      : ["EXECUTING", "PAUSED", "CANCELLING", "CANCELLED", "FAILED"].includes(
            task.status,
          )
        ? "execution"
        : task.status === "RESEARCHING" ||
            task.waiting_reason === "confirm_package"
          ? "research"
          : task.waiting_reason && task.waiting_reason !== "confirm_goal"
            ? "execution"
            : "chat";
  return `/tasks/${encodeURIComponent(task.id)}/${stage}`;
}

function taskActionLabel(task: Schema["TaskSummary"]): string {
  if (task.status === "COMPLETED") return "查看报告";
  if (task.waiting_reason === "confirm_goal") return "审阅目标";
  if (task.waiting_reason === "confirm_package") return "审阅方案";
  if (task.status === "WAITING_USER") return "处理决策";
  if (task.status === "RESEARCHING") return "查看研究";
  if (
    ["EXECUTING", "PAUSED", "CANCELLING", "CANCELLED", "FAILED"].includes(
      task.status,
    )
  ) {
    return "查看进度";
  }
  return "进入对话";
}

function activeStageKey(task: Schema["TaskSummary"]): "chat" | "research" | "execution" | "report" {
  const parts = taskPath(task).split("/");
  return (parts[3] as "chat" | "research" | "execution" | "report") ?? "chat";
}

function formatTime(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return iso;
  return date.toLocaleString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function statusDotColor(status: TaskStatus): string {
  const tone = statusTone(status);
  return {
    success: "bg-emerald-400",
    info: "bg-indigo-400",
    warning: "bg-amber-400",
    danger: "bg-rose-400",
    neutral: "bg-slate-500",
  }[tone];
}

function Shell({
  onStartNewChat,
  onOpenManualCreate,
  manualCreateOpen,
  onCloseManualCreate,
}: {
  onStartNewChat: () => void;
  onOpenManualCreate: () => void;
  manualCreateOpen: boolean;
  onCloseManualCreate: () => void;
}) {
  const health = useQuery({
    queryKey: ["health"],
    queryFn: api.health,
    retry: false,
    refetchInterval: 30000,
  });
  const tasksQuery = useQuery({
    queryKey: ["tasks"],
    queryFn: () => api.tasks(),
  });
  const location = useLocation();
  const navigate = useNavigate();
  const mainRef = useRef<HTMLElement>(null);

  useEffect(() => {
    mainRef.current?.focus();
  }, [location.pathname]);

  const tasks = tasksQuery.data ?? [];
  const quickTasks = tasks.slice(0, 6);
  const activeCount = tasks.filter(
    (t) => t.status === "EXECUTING" || t.status === "WAITING_USER",
  ).length;
  const apiOnline = health.isSuccess && health.data.status === "ok";

  const handleNewChat = () => {
    onStartNewChat();
    if (location.pathname !== "/") navigate("/");
  };

  return (
    <div className="flex min-h-screen flex-col bg-[#090B10] text-[#F3F4F6] md:flex-row">
      <a
        href="#main"
        className="sr-only focus:not-sr-only focus:fixed focus:left-4 focus:top-4 focus:z-50 focus:rounded-lg focus:border focus:border-indigo-400 focus:bg-[#11151E] focus:px-3.5 focus:py-2 focus:text-xs focus:font-medium focus:text-white"
      >
        跳转到主要内容
      </a>

      {/* Left Sidebar Rail */}
      <aside className="flex shrink-0 flex-col border-b border-[#1C2230] bg-[#0D1017] md:sticky md:top-0 md:h-screen md:w-60 md:border-b-0 md:border-r">
        <div className="flex items-center justify-between gap-2 px-4 py-3.5 md:px-4 md:pt-5 md:pb-3">
          <Link
            to="/"
            onClick={onStartNewChat}
            className="flex items-center gap-2.5 text-[15px] font-semibold tracking-[-0.02em] text-[#F3F4F6] transition-opacity hover:opacity-90"
          >
            <span className="flex h-7 w-7 items-center justify-center rounded-lg border border-indigo-400/35 bg-indigo-500/15 text-indigo-300 shadow-[inset_0_1px_0_rgba(255,255,255,0.12)]">
              <FlaskConical className="h-4 w-4" aria-hidden="true" />
            </span>
            <span>ReproAgent</span>
          </Link>
          <span className="rounded border border-[#242B3D] bg-[#141925] px-1.5 py-0.5 font-mono text-[10px] font-medium text-[#8B94A8]">
            LOCAL
          </span>
        </div>

        <div className="px-3 pb-3">
          <Button
            variant="primary"
            size="sm"
            onClick={handleNewChat}
            className="w-full justify-start"
          >
            <MessageSquarePlus className="h-3.5 w-3.5" aria-hidden="true" />
            <span>新建 Agent 对话</span>
          </Button>
        </div>

        <nav
          aria-label="主导航"
          className="flex items-center gap-1 px-3 pb-3 md:flex-col md:items-stretch md:gap-1"
        >
          <NavLink
            to="/"
            end
            className={({ isActive }) =>
              `flex items-center gap-2.5 rounded-lg px-2.5 py-2 text-[13px] font-medium transition-colors ${
                isActive
                  ? "bg-[#1A2030] text-[#F3F4F6] shadow-[inset_0_1px_0_rgba(255,255,255,0.05)]"
                  : "text-[#9CA3B4] hover:bg-[#141925] hover:text-[#E5E7EB]"
              }`
            }
          >
            <Sparkles className="h-4 w-4 shrink-0 text-indigo-400" aria-hidden="true" />
            <span>Research 对话</span>
          </NavLink>
          <NavLink
            to="/tasks"
            className={({ isActive }) =>
              `flex items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-[13px] font-medium transition-colors ${
                isActive
                  ? "bg-[#1A2030] text-[#F3F4F6] shadow-[inset_0_1px_0_rgba(255,255,255,0.05)]"
                  : "text-[#9CA3B4] hover:bg-[#141925] hover:text-[#E5E7EB]"
              }`
            }
          >
            <span className="flex items-center gap-2.5">
              <LayoutGrid className="h-4 w-4 shrink-0 text-[#8B94A8]" aria-hidden="true" />
              <span>任务总览</span>
            </span>
            {activeCount > 0 && (
              <span className="rounded-full border border-indigo-400/30 bg-indigo-500/15 px-1.5 py-0.2 font-mono text-[10px] text-indigo-300 tabular-nums">
                {activeCount}
              </span>
            )}
          </NavLink>
          <NavLink
            to="/settings"
            className={({ isActive }) =>
              `flex items-center gap-2.5 rounded-lg px-2.5 py-2 text-[13px] font-medium transition-colors ${
                isActive
                  ? "bg-[#1A2030] text-[#F3F4F6] shadow-[inset_0_1px_0_rgba(255,255,255,0.05)]"
                  : "text-[#9CA3B4] hover:bg-[#141925] hover:text-[#E5E7EB]"
              }`
            }
          >
            <SlidersHorizontal
              className="h-4 w-4 shrink-0 text-[#8B94A8]"
              aria-hidden="true"
            />
            <span>资源与模型</span>
          </NavLink>
        </nav>

        {/* Quick Task Switcher (Desktop) */}
        {quickTasks.length > 0 && (
          <div className="hidden flex-1 flex-col overflow-hidden border-t border-[#1A202D] px-3 pt-4 md:flex">
            <div className="mb-2 flex items-center justify-between px-2">
              <span className="text-[11px] font-medium tracking-wide text-[#6E778D]">
                任务会话
              </span>
              <button
                type="button"
                onClick={onOpenManualCreate}
                title="传统 Task Orchestrator 表单新建"
                className="rounded px-1.5 py-0.5 text-[10px] text-[#7C859B] transition-colors hover:bg-[#161C29] hover:text-[#E5E7EB]"
              >
                + 表单
              </button>
            </div>
            <div className="space-y-0.5 overflow-y-auto pr-1">
              {quickTasks.map((task) => {
                const active = location.pathname.startsWith(`/tasks/${encodeURIComponent(task.id)}/`);
                return (
                  <Link
                    key={task.id}
                    to={taskPath(task)}
                    className={`group flex items-center gap-2 rounded-lg px-2 py-1.5 text-xs transition-colors ${
                      active
                        ? "bg-indigo-500/12 text-[#F3F4F6]"
                        : "text-[#9CA3B4] hover:bg-[#141925] hover:text-[#E5E7EB]"
                    }`}
                  >
                    <span
                      className={`h-1.5 w-1.5 shrink-0 rounded-full ${statusDotColor(task.status)}`}
                    />
                    <span className="truncate">{task.title}</span>
                  </Link>
                );
              })}
            </div>
          </div>
        )}

        {/* Workspace Connection Footer */}
        <div className="mt-auto hidden border-t border-[#1A202D] p-3 md:block">
          <div className="rounded-lg border border-[#1E2433] bg-[#11151E] px-3 py-2.5">
            <div className="flex items-center justify-between gap-2">
              <span
                role="status"
                className="inline-flex items-center gap-2 text-xs font-medium text-[#E5E7EB]"
              >
                <span className="relative flex h-2 w-2 shrink-0">
                  {(isMock || apiOnline) && (
                    <span
                      className={`absolute inline-flex h-full w-full animate-ping rounded-full opacity-60 ${
                        isMock ? "bg-indigo-400" : "bg-emerald-400"
                      }`}
                    />
                  )}
                  <span
                    className={`relative inline-flex h-2 w-2 rounded-full ${
                      isMock
                        ? "bg-indigo-400"
                        : health.isPending
                          ? "bg-amber-400"
                          : apiOnline
                            ? "bg-emerald-400"
                            : "bg-rose-400"
                    }`}
                  />
                </span>
                {isMock
                  ? "Mock 演示环境"
                  : health.isPending
                    ? "检查 API…"
                    : apiOnline
                      ? "本地 API 已连接"
                      : "API 不可达"}
              </span>
            </div>
            <p className="mt-1 text-[11px] leading-relaxed text-[#7C859B]">
              Tool Gateway · 本地优先
            </p>
          </div>
        </div>
      </aside>

      {/* Main Canvas */}
      <div className="workspace-glow flex min-w-0 flex-1 flex-col">
        <main
          id="main"
          ref={mainRef}
          tabIndex={-1}
          className="mx-auto w-full max-w-[1520px] flex-1 px-4 py-5 sm:px-6 lg:px-8 lg:py-6"
        >
          <Outlet />
        </main>
      </div>

      <ManualOrchestratorModal
        open={manualCreateOpen}
        onClose={onCloseManualCreate}
      />
    </div>
  );
}

function Dashboard({
  onOpenManualCreate,
  onStartNewChat,
}: {
  onOpenManualCreate: () => void;
  onStartNewChat: () => void;
}) {
  const navigate = useNavigate();
  const { search, status, setSearch, setStatus } = useWorkspace();
  const query = useQuery({
    queryKey: ["tasks", search.trim(), status],
    queryFn: () => api.tasks(search, status),
    placeholderData: keepPreviousData,
  });
  const summary = useQuery({
    queryKey: ["dashboard"],
    queryFn: api.dashboard,
  });
  const filtered = query.data ?? [];
  const sandbox = summary.data?.sandbox_usage;

  return (
    <div className="space-y-6">
      {/* Compact Page Header */}
      <header className="flex flex-wrap items-end justify-between gap-4">
        <div>
          <div className="mb-1 flex items-center gap-2">
            <span className="font-mono text-[11px] uppercase tracking-wider text-indigo-400">
              Overview
            </span>
            {isMock && (
              <span className="rounded-full border border-indigo-400/25 bg-indigo-500/10 px-2 py-0.5 text-[10px] font-medium text-indigo-300">
                Mock 演示模式
              </span>
            )}
          </div>
          <h1 className="text-2xl font-semibold tracking-[-0.025em] text-[#F3F4F6]">
            任务总览
          </h1>
          <p className="mt-1 text-[13px] text-[#8B94A8]">
            从故障澄清、证据研究到隔离复现与独立验证，集中掌控每一项实验。
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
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
            <MessageSquarePlus className="h-4 w-4" aria-hidden="true" />
            与 Agent 对话建单
          </Button>
        </div>
      </header>

      {query.isPending ? (
        <Skeleton />
      ) : query.isError ? (
        <ErrorNotice
          message={query.error.message}
          retry={() => void query.refetch()}
        />
      ) : (
        <>
          {summary.isError && (
            <ErrorNotice message={summary.error.message} retry={() => void summary.refetch()} />
          )}
          {/* 4 Bento KPI Cards */}
          <div className="grid grid-cols-2 gap-3.5 lg:grid-cols-4">
            <div className="rounded-xl border border-[#1F2533] bg-[#11151E] p-4 transition-colors hover:border-[#2C354A]">
              <div className="flex items-center justify-between">
                <span className="text-xs font-medium text-[#9CA3B4]">待确认</span>
                <span className="flex h-7 w-7 items-center justify-center rounded-lg border border-amber-500/25 bg-amber-500/10 text-amber-300">
                  <AlertTriangle className="h-3.5 w-3.5" aria-hidden="true" />
                </span>
              </div>
              <div className="mt-3 flex items-baseline gap-2">
                <strong className="text-3xl font-semibold tracking-tight text-amber-300 tabular-nums">
                  {summary.data?.waiting_confirmation ?? "—"}
                </strong>
                <span className="text-[11px] text-[#7C859B]">项待审阅</span>
              </div>
              <p className="mt-1.5 text-[11px] text-[#7C859B]">
                目标或方案包等待你的确认
              </p>
            </div>

            <div className="rounded-xl border border-[#1F2533] bg-[#11151E] p-4 transition-colors hover:border-[#2C354A]">
              <div className="flex items-center justify-between">
                <span className="text-xs font-medium text-[#9CA3B4]">执行中</span>
                <span className="flex h-7 w-7 items-center justify-center rounded-lg border border-indigo-400/25 bg-indigo-500/12 text-indigo-300">
                  <Activity className="h-3.5 w-3.5" aria-hidden="true" />
                </span>
              </div>
              <div className="mt-3 flex items-baseline gap-2">
                <strong className="text-3xl font-semibold tracking-tight text-[#F3F4F6] tabular-nums">
                  {summary.data?.executing ?? "—"}
                </strong>
                <span className="text-[11px] text-[#7C859B]">项运行中</span>
              </div>
              <p className="mt-1.5 text-[11px] text-[#7C859B]">
                隔离沙箱正在执行与验证
              </p>
            </div>

            <div className="rounded-xl border border-[#1F2533] bg-[#11151E] p-4 transition-colors hover:border-[#2C354A]">
              <div className="flex items-center justify-between">
                <span className="text-xs font-medium text-[#9CA3B4]">排队中</span>
                <span className="flex h-7 w-7 items-center justify-center rounded-lg border border-[#283044] bg-[#171C28] text-[#8B94A8]">
                  <Clock className="h-3.5 w-3.5" aria-hidden="true" />
                </span>
              </div>
              <div className="mt-3 flex items-baseline gap-2">
                <strong className="text-3xl font-semibold tracking-tight text-[#9CA3B4] tabular-nums">
                  {summary.data?.queued ?? "—"}
                </strong>
              </div>
              <p className="mt-1.5 text-[11px] text-[#7C859B]">
                等待分配运行资源
              </p>
            </div>

            <div className="rounded-xl border border-[#1F2533] bg-[#11151E] p-4 transition-colors hover:border-[#2C354A]">
              <div className="flex items-center justify-between">
                <span className="text-xs font-medium text-[#9CA3B4]">沙箱占用</span>
                <span className="flex h-7 w-7 items-center justify-center rounded-lg border border-emerald-500/25 bg-emerald-500/10 text-emerald-300">
                  <Box className="h-3.5 w-3.5" aria-hidden="true" />
                </span>
              </div>
              <div className="mt-3 flex items-baseline gap-2">
                <strong className="text-3xl font-semibold tracking-tight text-[#9CA3B4] tabular-nums">
                  {sandbox ? `${sandbox.used} / ${sandbox.capacity}` : "—"}
                </strong>
              </div>
              <div className="mt-2.5 h-1.5 w-full overflow-hidden rounded-full bg-[#1A202E]">
                <div className="h-full rounded-full bg-indigo-500/40"
                  style={{ width: sandbox?.capacity ? `${sandbox.used / sandbox.capacity * 100}%` : "0%" }} />
              </div>
              <p className="mt-1.5 text-[11px] text-[#7C859B]">
                已占用 / 沙箱总量
              </p>
            </div>
          </div>

          {/* Tasks Table Panel */}
          <Panel
            title="近期任务"
            subtitle={`共 ${filtered.length} 项匹配任务`}
            accentBar
            noPadding
            headerRight={
              <div className="flex flex-wrap items-center gap-2">
                <div className="relative">
                  <Search
                    className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[#7C859B]"
                    aria-hidden="true"
                  />
                  <input
                    aria-label="搜索任务"
                    placeholder="搜索任务名或编号…"
                    value={search}
                    onChange={(e) => setSearch(e.target.value)}
                    className="h-8 w-44 rounded-lg border border-[#252C3E] bg-[#161B26] pl-8 pr-3 text-xs text-[#F3F4F6] placeholder:text-[#6E778D] focus:border-indigo-400/60 focus:outline-none sm:w-56"
                  />
                </div>
                <select
                  aria-label="筛选任务状态"
                  value={status}
                  onChange={(e) => setStatus(e.target.value as TaskStatus | "")}
                  className="h-8 rounded-lg border border-[#252C3E] bg-[#161B26] px-2.5 text-xs text-[#E5E7EB] focus:border-indigo-400/60 focus:outline-none"
                >
                  <option value="">全部状态</option>
                  {(Object.keys(statusLabels) as TaskStatus[]).map((value) => (
                    <option key={value} value={value}>
                      {statusLabels[value]}
                    </option>
                  ))}
                </select>
              </div>
            }
          >
            {filtered.length ? (
              <div className="overflow-x-auto">
                <table className="w-full border-collapse text-left text-[13px]">
                  <thead>
                    <tr className="border-b border-[#1C2230] bg-[#0E121A] text-[11px] font-medium text-[#7C859B]">
                      <th className="px-4 py-2.5">任务</th>
                      <th className="hidden px-4 py-2.5 xl:table-cell">编号</th>
                      <th className="px-4 py-2.5">状态</th>
                      <th className="hidden px-4 py-2.5 lg:table-cell">最近更新</th>
                      <th className="px-4 py-2.5 text-right">操作</th>
                    </tr>
                  </thead>
                  <tbody className="divide-y divide-[#1A202D]">
                    {filtered.map((task) => {
                      const destination = taskPath(task);
                      const isFlowDemo = task.id === "demo-flow";
                      return (
                        <tr
                          key={task.id}
                          className="group transition-colors hover:bg-[#161B27]"
                        >
                          <td className="min-w-[180px] px-4 py-3">
                            <div className="flex flex-wrap items-center gap-2">
                              <Link
                                to={destination}
                                className="font-medium text-[#F3F4F6] transition-colors group-hover:text-indigo-300"
                              >
                                {task.title}
                              </Link>
                              {isFlowDemo && (
                                <span className="rounded border border-indigo-400/30 bg-indigo-500/12 px-1.5 py-0.5 font-mono text-[10px] text-indigo-300">
                                  可交互流转
                                </span>
                              )}
                            </div>
                            <div className="mt-1 flex flex-wrap items-center gap-2 text-[11px]">
                              <span className="font-mono text-[#7C859B] xl:hidden">
                                {task.id}
                              </span>
                              {task.waiting_reason && (
                                <span className="text-amber-300/90">
                                  {waitingReasonLabels[task.waiting_reason]}
                                </span>
                              )}
                            </div>
                          </td>
                          <td className="hidden whitespace-nowrap px-4 py-3 xl:table-cell">
                            <span className="rounded border border-[#242B3D] bg-[#151A26] px-2 py-0.5 font-mono text-[11px] text-[#9CA3B4]">
                              {task.id}
                            </span>
                          </td>
                          <td className="whitespace-nowrap px-4 py-3">
                            <StatusBadge status={task.status} />
                          </td>
                          <td className="hidden whitespace-nowrap px-4 py-3 font-mono text-xs text-[#8B94A8] tabular-nums lg:table-cell">
                            {formatTime(task.updated_at)}
                          </td>
                          <td className="whitespace-nowrap px-4 py-3 text-right">
                            <Link
                              to={destination}
                              className="inline-flex items-center gap-1 rounded-lg border border-[#262E42] bg-[#151A26] px-2.5 py-1.5 text-xs font-medium text-[#D1D5DB] transition-colors hover:border-indigo-400/40 hover:bg-indigo-500/15 hover:text-indigo-200"
                            >
                              {taskActionLabel(task)}
                              <ArrowRight className="h-3 w-3" aria-hidden="true" />
                            </Link>
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            ) : (
              <div className="p-6">
                <EmptyState title="没有匹配的任务">
                  <div className="mt-3">
                    <Button
                      size="sm"
                      onClick={() => {
                        setSearch("");
                        setStatus("");
                      }}
                    >
                      清除筛选条件
                    </Button>
                  </div>
                </EmptyState>
              </div>
            )}
          </Panel>
        </>
      )}
    </div>
  );
}

function useTaskUpdate(id: string) {
  const client = useQueryClient();
  const navigate = useNavigate();
  const location = useLocation();
  return {
    onSuccess: (updated: Schema["TaskDetail"]) => {
      client.setQueryData(["task", id], updated);
      void client.invalidateQueries({ queryKey: ["tasks"] });
      void client.invalidateQueries({ queryKey: ["dashboard"] });
      void client.invalidateQueries({ queryKey: ["messages", id] });
      void client.invalidateQueries({ queryKey: ["progress", id] });
      void client.invalidateQueries({ queryKey: ["events", id] });
      const destination = taskPath(updated);
      if (destination !== location.pathname) navigate(destination);
    },
    onError: () => {
      void client.invalidateQueries({ queryKey: ["task", id] });
      void client.invalidateQueries({ queryKey: ["goal", id] });
      void client.invalidateQueries({ queryKey: ["plan", id] });
    },
  };
}

function useDemoAdvance(task: Schema["TaskDetail"]) {
  return useMutation({
    mutationFn: (action: DemoAction) => api.advanceDemo(task.id, action, task.revision),
    ...useTaskUpdate(task.id),
  });
}

function DemoFlowAdvanceButton({ task }: { task: Schema["TaskDetail"] }) {
  const advance = useDemoAdvance(task);
  const action = task.status === "CREATED" ? "prepare_goal"
    : task.status === "RESEARCHING" ? "prepare_plan" : null;

  if (!isMock || !isDemoFlow(task.id) || (!action && !advance.isError)) return null;

  return (
    <div className="flex flex-col items-end gap-2">
      {action && (
        <Button
          variant="primary"
          size="sm"
          disabled={advance.isPending}
          onClick={() => advance.mutate(action)}
        >
          <Play className="h-3.5 w-3.5" aria-hidden="true" />
          演示推进：{demoActions[action]}
        </Button>
      )}
      {advance.isError && <ErrorNotice message={advance.error.message} />}
    </div>
  );
}

function TaskLayout() {
  const { id = "" } = useParams();
  const query = useQuery({
    queryKey: ["task", id],
    queryFn: () => api.task(id),
    refetchInterval: 3000,
    retry: false,
  });

  const client = useQueryClient();
  useEffect(() => {
    if (query.data) for (const key of ['goal','plan','messages','progress']) void client.invalidateQueries({queryKey:[key,id]});
  }, [query.data?.revision,client,id]);
  if (query.isPending) return <Skeleton />;
  if (query.isError) {
    return (
      <ErrorNotice
        message={query.error.message}
        retry={() => void query.refetch()}
      />
    );
  }

  const task = query.data;
  const currentStage = activeStageKey(task);

  const stages = [
    { key: "chat", num: "01", label: "目标对话", Icon: MessageSquare },
    { key: "research", num: "02", label: "研究方案", Icon: BookOpen },
    { key: "execution", num: "03", label: "执行监控", Icon: Terminal },
    { key: "report", num: "04", label: "验证报告", Icon: FileCheck2 },
  ] as const;

  return (
    <div className="space-y-5">
      {/* Compact Unified Task Header */}
      <header className="space-y-3 border-b border-[#1C2230] pb-4">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0 space-y-1.5">
            <div className="flex flex-wrap items-center gap-2 text-xs">
              <Link
                to="/tasks"
                className="inline-flex items-center gap-1 text-[#8B94A8] transition-colors hover:text-[#F3F4F6]"
              >
                <ArrowLeft className="h-3.5 w-3.5" aria-hidden="true" />
                任务总览
              </Link>
              <span className="text-[#3C465E]">/</span>
              <span className="rounded border border-[#252D40] bg-[#141925] px-2 py-0.5 font-mono text-[11px] text-[#A1A9BC]">
                {task.id}
              </span>
              <StatusBadge status={task.status} />
            </div>
            <h1 className="text-xl font-semibold tracking-[-0.02em] text-[#F3F4F6] sm:text-2xl">
              {task.title}
            </h1>
          </div>

          <DemoFlowAdvanceButton key={`demo:${id}`} task={task} />
        </div>

        {/* HITL Waiting Reason Callout */}
        {task.waiting_reason && (
          <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber-500/30 bg-amber-500/8 px-3.5 py-2.5 text-xs text-amber-200">
            <div className="flex items-center gap-2.5">
              <ShieldAlert
                className="h-4 w-4 shrink-0 text-amber-400"
                aria-hidden="true"
              />
              <span>
                <strong className="font-semibold text-amber-300">
                  {waitingReasonLabels[task.waiting_reason]}
                </strong>
                <span className="ml-2 text-amber-200/80">
                  当前任务等待人工决策，请核对下方信息后确认继续。
                </span>
              </span>
            </div>
          </div>
        )}

        {/* Stage Stepper Navigation */}
        <nav
          aria-label="任务阶段"
          className="flex items-center gap-1.5 overflow-x-auto pt-1"
        >
          {stages.map(({ key, num, label, Icon }) => {
            const isCurrentStage = currentStage === key;
            return (
              <NavLink
                key={key}
                to={`/tasks/${encodeURIComponent(id)}/${key}`}
                className={({ isActive }) =>
                  `inline-flex items-center gap-2 whitespace-nowrap rounded-lg border px-3 py-1.5 text-xs font-medium transition-colors ${
                    isActive
                      ? "border-indigo-400/40 bg-indigo-500/15 text-[#F3F4F6]"
                      : "border-transparent bg-transparent text-[#8B94A8] hover:border-[#22293A] hover:bg-[#141925] hover:text-[#E5E7EB]"
                  }`
                }
              >
                <span className="font-mono text-[10px] text-[#6E778D]">
                  {num}
                </span>
                <Icon className="h-3.5 w-3.5 shrink-0" aria-hidden="true" />
                <span>{label}</span>
                {isCurrentStage && (
                  <span
                    className="h-1.5 w-1.5 rounded-full bg-indigo-400"
                    title="当前所处阶段"
                  />
                )}
              </NavLink>
            );
          })}
        </nav>
      </header>

      <Outlet key={`stage:${id}`} context={task} />
    </div>
  );
}

function Chat() { const { id } = useParams(); return <M1Chat key={id} />; }
function Research() { const { id } = useParams(); return <M1Research key={id} />; }
function Execution() { const { id } = useParams(); return <M1Execution key={id} />; }
function Report() { const { id } = useParams(); return <M1Report key={id} />; }

function Settings() {
  return (
    <div className="space-y-6">
      <header>
        <span className="font-mono text-[11px] uppercase tracking-wider text-indigo-400">
          Resources &amp; Models
        </span>
        <h1 className="mt-1 text-2xl font-semibold tracking-[-0.025em] text-[#F3F4F6]">
          资源与模型
        </h1>
        <p className="mt-1 text-[13px] text-[#8B94A8]">
          管理本地隔离沙箱生命周期，独立配置 Research 与 Execution 双 Agent 模型接入。
        </p>
      </header>

      <Panel
        title="本地沙箱"
        subtitle="CPU / 内存配额、租约与 TTL"
        accentBar
        icon={<Box className="h-4 w-4" />}
      >
        <EmptyState title="资源接口待接入">
          宿主机沙箱实例列表、停止与释放操作将在 M2 对接服务端控制平面后启用。
        </EmptyState>
      </Panel>

      <div className="grid grid-cols-1 gap-5 lg:grid-cols-2">
        {[
          {
            name: "Research Agent",
            desc: "负责问题澄清、外部资料检索与候选方案推导",
          },
          {
            name: "Execution Agent",
            desc: "负责隔离沙箱内的故障复现、补丁执行与日志采集",
          },
        ].map((agent) => (
          <Panel
            key={agent.name}
            title={agent.name}
            subtitle={agent.desc}
            accentBar
            icon={<Bot className="h-4 w-4" />}
            footer={
              <div className="flex items-center justify-end gap-2">
                <Button size="sm" disabled>
                  测试连接
                </Button>
                <Button variant="primary" size="sm" disabled>
                  保存配置 · M2
                </Button>
              </div>
            }
          >
            <div className="space-y-3.5">
              <label className="block space-y-1.5 text-xs">
                <span className="font-medium text-[#CBD5E1]">模型提供方</span>
                <input
                  disabled
                  placeholder="模型配置将在 M2 接入（如 OpenAI / Anthropic / 本地兼容接口）"
                  className="h-9 w-full rounded-lg border border-[#242B3D] bg-[#141925] px-3 text-xs text-[#E5E7EB] placeholder:text-[#687187]"
                />
              </label>

              <label className="block space-y-1.5 text-xs">
                <span className="inline-flex items-center gap-1.5 font-medium text-[#CBD5E1]">
                  <KeyRound className="h-3.5 w-3.5 text-[#7C859B]" />
                  API Key
                </span>
                <div className="relative">
                  <input
                    disabled
                    type="password"
                    placeholder="凭据仅由宿主机控制平面掩码保存"
                    autoComplete="off"
                    className="h-9 w-full rounded-lg border border-[#242B3D] bg-[#141925] px-3 pr-9 font-mono text-xs text-[#E5E7EB] placeholder:font-sans placeholder:text-[#687187]"
                  />
                  <Lock
                    className="pointer-events-none absolute right-3 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[#687187]"
                    aria-hidden="true"
                  />
                </div>
              </label>
            </div>
          </Panel>
        ))}
      </div>

      <Panel
        title="新任务默认配额"
        subtitle="每次新建实验任务的默认安全上限（M2 开放保存）"
        footer={
          <div className="flex justify-end">
            <Button variant="primary" size="sm" disabled>
              保存默认值 · M2
            </Button>
          </div>
        }
      >
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-3">
          {[
            { label: "执行时限", value: "15 分钟" },
            { label: "沙箱保留期 (TTL)", value: "2 小时" },
            { label: "单任务 Token 上限", value: "12,000" },
          ].map((item) => (
            <label key={item.label} className="block space-y-1.5 text-xs">
              <span className="font-medium text-[#CBD5E1]">{item.label}</span>
              <input
                disabled
                value={item.value}
                className="h-9 w-full rounded-lg border border-[#242B3D] bg-[#141925] px-3 font-mono text-xs text-[#9CA3B4] tabular-nums"
              />
            </label>
          ))}
        </div>
      </Panel>
    </div>
  );
}

export function App() {
  const [chatSessionKey, setChatSessionKey] = useState(0);
  const [manualCreateOpen, setManualCreateOpen] = useState(false);

  const resetChat = () => setChatSessionKey((k) => k + 1);

  return (
    <Routes>
      <Route
        element={
          <Shell
            onStartNewChat={resetChat}
            onOpenManualCreate={() => setManualCreateOpen(true)}
            manualCreateOpen={manualCreateOpen}
            onCloseManualCreate={() => setManualCreateOpen(false)}
          />
        }
      >
        <Route
          index
          element={
            <HomeChat
              key={chatSessionKey}
              onResetSession={resetChat}
              onOpenManualCreate={() => setManualCreateOpen(true)}
            />
          }
        />
        <Route
          path="tasks"
          element={
            <Dashboard
              onOpenManualCreate={() => setManualCreateOpen(true)}
              onStartNewChat={resetChat}
            />
          }
        />
        <Route path="tasks/:id" element={<TaskLayout />}>
          <Route index element={<Navigate to="chat" replace />} />
          <Route path="chat" element={<Chat />} />
          <Route path="research" element={<Research />} />
          <Route path="execution" element={<Execution />} />
          <Route path="report" element={<Report />} />
        </Route>
        <Route path="settings" element={<Settings />} />
        <Route
          path="*"
          element={
            <EmptyState title="页面不存在">
              <Link
                to="/"
                className="text-indigo-400 underline-offset-4 hover:underline"
              >
                返回首页对话
              </Link>
            </EmptyState>
          }
        />
      </Route>
    </Routes>
  );
}
