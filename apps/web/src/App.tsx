import { useEffect, useRef, useState } from "react";
import {
  keepPreviousData,
  skipToken,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import {
  Activity,
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  BookOpen,
  Bot,
  Box,
  CheckCircle2,
  Circle,
  Clock,
  Cpu,
  Download,
  FileCheck2,
  FileCode2,
  FileText,
  FlaskConical,
  HardDrive,
  HeartPulse,
  KeyRound,
  LayoutGrid,
  Lock,
  MessageSquare,
  MessageSquarePlus,
  Paperclip,
  Pause,
  Play,
  Plus,
  Radio,
  Search,
  Send,
  ShieldAlert,
  ShieldCheck,
  SlidersHorizontal,
  Sparkles,
  Square,
  Target,
  Terminal,
  User,
  WifiOff,
} from "lucide-react";
import {
  Link,
  NavLink,
  Navigate,
  Outlet,
  Route,
  Routes,
  useLocation,
  useNavigate,
  useOutletContext,
  useParams,
} from "react-router-dom";
import { api, isMock } from "./api/client";
import {
  goalReference,
  mergeEvents,
  type Schema,
  type TaskEvent,
  type TaskStatus,
  type Verdict,
} from "./api/contracts";
import { demoActions, isDemoFlow, type DemoAction } from "./api/demo";
import {
  Button,
  CodeDiffViewer,
  EmptyState,
  ErrorNotice,
  FactLevelTag,
  Panel,
  Skeleton,
  StatusBadge,
  TerminalLogViewer,
  VersionTag,
  statusLabels,
  statusTone,
  verdictDescriptions,
  verdictLabels,
  waitingReasonLabels,
} from "./components";
import { useWorkspace } from "./store";
import { HomeChat, ManualOrchestratorModal } from "./HomeChat";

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
    enabled: isMock,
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
        {isMock && quickTasks.length > 0 && (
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

function ContractPending() {
  return (
    <EmptyState
      title="业务接口待接入"
      icon={<WifiOff className="h-5 w-5 text-amber-400" />}
    >
      当前真实 API 仅提供健康检查。运行{" "}
      <code className="rounded bg-[#171C28] px-1.5 py-0.5 font-mono text-[11px] text-indigo-300">
        npm run dev:mock
      </code>{" "}
      可浏览完整深色工作台演示。
    </EmptyState>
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
    enabled: isMock,
    placeholderData: keepPreviousData,
  });
  const summary = useQuery({
    queryKey: ["dashboard"],
    queryFn: api.dashboard,
    enabled: isMock,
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

      {!isMock ? (
        <ContractPending />
      ) : query.isPending ? (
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

  if (!isDemoFlow(task.id) || (!action && !advance.isError)) return null;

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
    enabled: isMock,
    retry: false,
  });

  if (!isMock) return <ContractPending />;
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
                  当前任务已暂停在人工决策门禁，请核对下方信息后确认继续（Mock 演示态）。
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

function Chat() {
  const task = useOutletContext<Schema["TaskDetail"]>();
  const { id } = task;
  const [text, setText] = useState("");
  const client = useQueryClient();
  const messages = useQuery({ queryKey: ["messages", id], queryFn: () => api.messages(id) });
  const hasGoal = task.status !== "CREATED";
  const goal = useQuery({
    queryKey: ["goal", id],
    queryFn: () => api.goal(id),
    enabled: hasGoal,
  });
  const send = useMutation({
    mutationFn: (value: string) => api.addMessage(id, { text: value }),
    onSuccess: () => {
      setText("");
      void client.invalidateQueries({ queryKey: ["messages", id] });
      void client.invalidateQueries({ queryKey: ["events", id] });
    },
  });
  const update = useTaskUpdate(id);
  const confirm = useMutation({
    mutationFn: (reviewed: Schema["VersionRef"]) =>
      api.confirmGoal(id, { reviewed, expected_revision: task.revision }),
    onSuccess: (result) => update.onSuccess(result.task),
    onError: update.onError,
  });
  const goalCard = goal.data;
  const isConfirmed = goalCard?.content_hash === task.goal_version?.content_hash &&
    goalCard?.goal_id === task.goal_version?.object_id &&
    goalCard?.version === task.goal_version?.version;

  return (
    <div className="grid grid-cols-1 gap-5 lg:grid-cols-[1.22fr_0.9fr]">
      {/* Left: Conversational Clarification Stream */}
      <Panel
        title="问题澄清"
        subtitle="Research Agent · 事实提取与边界确认"
        icon={<MessageSquare className="h-4 w-4" />}
        headerRight={
          <Button size="sm" disabled title="M1 接入附件上传">
            <Paperclip className="h-3.5 w-3.5" aria-hidden="true" />
            添加附件
          </Button>
        }
        footer={
          <form onSubmit={(event) => {
            event.preventDefault();
            if (text.trim()) send.mutate(text.trim());
          }}>
            <div className="rounded-xl border border-[#262E42] bg-[#131823] p-2.5 transition-colors focus-within:border-indigo-400/50">
              <textarea
                rows={3}
                aria-label="补充问题"
                value={text}
                disabled={send.isPending}
                onChange={(event) => setText(event.target.value)}
                placeholder="补充问题现象、报错堆栈或环境版本…"
                className="w-full resize-none bg-transparent text-[13px] leading-relaxed text-[#E5E7EB] placeholder:text-[#6E778D] focus:outline-none"
              />
              <div className="mt-2 flex items-center justify-between gap-2 border-t border-[#1D2434] pt-2">
                <span className="text-[11px] text-[#7C859B]">文本消息</span>
                <Button type="submit" variant="primary" size="sm" disabled={!text.trim() || send.isPending}>
                  <Send className="h-3.5 w-3.5" aria-hidden="true" />
                  发送
                </Button>
              </div>
            </div>
            {send.isError && <ErrorNotice message={send.error.message} />}
          </form>
        }
      >
        <div className="space-y-4">
          {messages.isPending && <Skeleton />}
          {messages.isError && (
            <ErrorNotice message={messages.error.message} retry={() => void messages.refetch()} />
          )}
          {messages.data?.length === 0 && <EmptyState title="暂无消息" />}
          {messages.data?.map((message) => {
            const fromUser = message.role === "user";
            const Icon = fromUser ? User : Bot;
            return (
              <div key={message.message_id} className={fromUser ? "flex justify-end" : "flex"}>
                <article className={`max-w-[88%] break-words rounded-2xl border px-4 py-3 ${
                  fromUser ? "rounded-tr-sm border-indigo-400/25 bg-indigo-500/12"
                    : "rounded-tl-sm border-[#22293A] bg-[#151A26]"
                }`}>
                  <div className="flex items-center gap-2 text-[11px] text-[#A1A9BC]">
                    <Icon className="h-3.5 w-3.5 text-indigo-300" aria-hidden="true" />
                    <span>{fromUser ? "你" : "Research Agent · 样例回复"}</span>
                    <time dateTime={message.created_at} className="font-mono">{formatTime(message.created_at)}</time>
                  </div>
                  <p className="mt-2 whitespace-pre-wrap text-[13px] text-[#D4DCEB]">{message.text}</p>
                </article>
              </div>
            );
          })}
        </div>
      </Panel>

      {/* Right: Structured Goal Card */}
      <Panel
        title="目标卡片"
        subtitle="确认后冻结版本并启动研究"
        accentBar
        icon={<Target className="h-4 w-4" />}
        headerRight={goalCard && <VersionTag version={goalCard.version} frozen={isConfirmed} />}
        footer={
          <div className="flex items-center justify-between gap-2.5">
            <Button size="sm" disabled title="M1 接入草稿保存">
              保存草稿
            </Button>
            <Button
              variant="primary"
              size="sm"
              disabled={!goalCard || !isDemoFlow(id) || task.waiting_reason !== "confirm_goal" || confirm.isPending}
              onClick={() => goalCard && confirm.mutate(goalReference(goalCard))}
              className="flex-1 sm:flex-initial"
            >
              确认目标并开始研究
              <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
            </Button>
          </div>
        }
      >
        {!hasGoal && <EmptyState title="等待生成目标卡片" />}
        {hasGoal && goal.isPending && <Skeleton />}
        {goal.isError && (
          <ErrorNotice message={goal.error.message} retry={() => void goal.refetch()} />
        )}
        {goalCard && (
          <div className="space-y-3">
            {[
              { ...goalCard.observed_behavior, name: "问题现象" },
              { ...goalCard.expected_behavior, name: "预期行为" },
              ...goalCard.environment,
            ].map((fact) => (
              <div key={fact.name} className="rounded-lg border border-[#202737] bg-[#151A25] p-3">
                <div className="mb-1.5 flex items-center justify-between gap-2">
                  <span className="text-xs font-semibold text-[#E5E7EB]">{fact.name}</span>
                  <FactLevelTag level={fact.level} />
                </div>
                <p className="text-[13px] text-[#D4DCEB]">{fact.value ?? "待补充"}</p>
              </div>
            ))}
            <div className="rounded-lg border border-[#202737] bg-[#151A25] p-3">
              <h3 className="mb-2 text-xs font-semibold text-[#E5E7EB]">验收标准</h3>
              <ul className="space-y-1 text-xs text-[#D4DCEB]">
                {goalCard.acceptance_criteria.map((fact, index) => (
                  <li key={index}>{fact.value ?? "待补充"}</li>
                ))}
              </ul>
            </div>
            <div className="rounded-lg border border-[#1E2535] bg-[#0F131B] px-3 py-2.5 text-[11px] text-[#8B94A8]">
              搜索 {goalCard.budget.max_search_rounds} 轮 · 迭代 {goalCard.budget.max_iterations} 次 ·{" "}
              {goalCard.budget.max_execution_ms / 1000} 秒 · {goalCard.budget.max_tokens} Token
            </div>
          </div>
        )}
        {confirm.isError && <ErrorNotice message={confirm.error.message} />}
      </Panel>
    </div>
  );
}

function Research() {
  const task = useOutletContext<Schema["TaskDetail"]>();
  const { id } = task;
  const [selectedPlanId, setSelectedPlanId] = useState<string | null>(null);
  const [highlightedSourceId, setHighlightedSourceId] = useState<string | null>(null);
  const hasPlan = task.waiting_reason === "confirm_package" || Boolean(task.latest_run_id);
  const query = useQuery({
    queryKey: ["plan", id],
    queryFn: () => api.plan(id),
    enabled: hasPlan,
  });
  const update = useTaskUpdate(id);
  const confirm = useMutation({
    mutationFn: (body: Schema["PlanConfirmationRequest"]) => api.confirmPlan(id, body),
    onSuccess: (result) => update.onSuccess(result.task),
    onError: update.onError,
  });
  if (!hasPlan) return <EmptyState title="等待生成候选方案" />;
  if (query.isPending) return <Skeleton />;
  if (query.isError) {
    return <ErrorNotice message={query.error.message} retry={() => void query.refetch()} />;
  }
  const draft = query.data;
  const sources = draft.source_evidence;
  const selectedPlan = draft.candidates.find((candidate) => candidate.candidate_id === selectedPlanId)
    ?? draft.candidates[0];

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between gap-2 rounded-lg border border-[#22293A] bg-[#11151E] px-3.5 py-2 text-xs text-[#9CA3B4]">
        <span className="inline-flex items-center gap-2">
          <Sparkles className="h-3.5 w-3.5 text-indigo-400" aria-hidden="true" />
          点击候选方案可以切换审阅内容，点击来源标签可以定位证据。
        </span>
      </div>

      <div className="grid grid-cols-1 gap-5 xl:grid-cols-[0.85fr_1.15fr_0.95fr]">
        {/* Left: Evidence Sources */}
        <Panel
          title="证据来源"
          subtitle="Mock 证据摘录"
          icon={<BookOpen className="h-4 w-4" />}
          headerRight={
            <span className="rounded bg-[#171C28] px-2 py-0.5 font-mono text-[11px] text-[#9CA3B4] tabular-nums">
              {sources.length}
            </span>
          }
        >
          <div className="space-y-3">
            {sources.map((src) => {
              const highlighted = highlightedSourceId === src.evidence_id;
              return (
                <button
                  key={src.evidence_id}
                  type="button"
                  onClick={() =>
                    setHighlightedSourceId(highlighted ? null : src.evidence_id)
                  }
                  className={`w-full rounded-xl border p-3 text-left transition-all ${
                    highlighted
                      ? "border-indigo-400/60 bg-indigo-500/12 shadow-[0_0_0_1px_rgba(129,140,248,0.25)]"
                      : "border-[#202737] bg-[#151A25] hover:border-[#2F3950]"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-mono text-[10px] font-medium text-indigo-300">
                      {src.locator ?? src.evidence_id}
                    </span>
                    <span className="rounded bg-[#0E121A] px-1.5 py-0.5 text-[10px] text-[#7C859B]">
                      演示样例
                    </span>
                  </div>
                  <h3 className="mt-1.5 text-[13px] font-semibold text-[#F3F4F6]">
                    {src.source_url.split("/")[2] ?? src.evidence_id}
                  </h3>
                  <p className="mt-1 text-xs leading-relaxed text-[#9CA3B4]">
                    {src.excerpt}
                  </p>
                </button>
              );
            })}
          </div>
        </Panel>

        {/* Middle: Candidate Plans */}
        <Panel
          title="候选方案"
          subtitle="区分外部出处与 Agent 推导"
          accentBar
          headerRight={<VersionTag version={draft.reference.version} />}
        >
          <div className="space-y-3">
            {draft.candidates.map((plan) => {
              const selected = plan.candidate_id === selectedPlan?.candidate_id;
              return (
                <div
                  key={plan.candidate_id}
                  onClick={() => setSelectedPlanId(plan.candidate_id)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      setSelectedPlanId(plan.candidate_id);
                    }
                  }}
                  role="radio"
                  aria-checked={selected}
                  tabIndex={0}
                  className={`cursor-pointer rounded-xl border p-4 transition-all ${
                    selected
                      ? "border-indigo-400/60 bg-indigo-500/10"
                      : "border-[#202737] bg-[#151A25] hover:border-[#313B52]"
                  }`}
                >
                  <div className="flex items-start justify-between gap-3">
                    <div className="flex items-center gap-2.5">
                      <span
                        className={`flex h-4 w-4 shrink-0 items-center justify-center rounded-full border ${
                          selected
                            ? "border-indigo-400 bg-indigo-500"
                            : "border-[#4B556B]"
                        }`}
                      >
                        {selected && (
                          <span className="h-1.5 w-1.5 rounded-full bg-white" />
                        )}
                      </span>
                      <h3 className="text-sm font-semibold text-[#F3F4F6]">
                        {plan.title}
                      </h3>
                    </div>
                    <span className="shrink-0 rounded-md border border-indigo-400/25 bg-indigo-500/12 px-2 py-0.5 text-[10px] font-medium text-indigo-300">
                      候选方案
                    </span>
                  </div>

                  <p className="mt-2 pl-6.5 text-xs leading-relaxed text-[#A1A9BC]">
                    {plan.prerequisites.join(" ")}
                  </p>

                  <pre className="mt-3 overflow-x-auto rounded-lg border border-[#1E2536] bg-[#0B0E15] px-3 py-2 font-mono text-[12px] text-indigo-200">
                    {plan.steps.join("\n")}
                  </pre>

                  <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5">
                      {plan.evidence_ids.map((srcId) => {
                        const src = sources.find((source) => source.evidence_id === srcId);
                        if (!src) return null;
                        return (
                          <button
                            key={srcId}
                            type="button"
                            onClick={(e) => {
                              e.stopPropagation();
                              setHighlightedSourceId(srcId);
                            }}
                            className="rounded border border-[#283249] bg-[#11151E] px-2 py-0.5 font-mono text-[10px] text-indigo-300 transition-colors hover:border-indigo-400/50 hover:bg-indigo-500/15"
                          >
                            {src.locator ?? src.evidence_id}
                          </button>
                        );
                      })}
                    </div>
                    <span className="text-[11px] text-[#7C859B]">
                      并非已验证结论
                    </span>
                  </div>
                </div>
              );
            })}
          </div>
        </Panel>

        {/* Right: Pre-Execution Approval Sheet */}
        <Panel
          title="执行前审阅"
          subtitle="确认冻结判据与安全边界"
          accentBar
          icon={<ShieldCheck className="h-4 w-4" />}
          headerRight={<VersionTag version={task.package_version?.version ?? draft.reference.version} frozen={Boolean(task.package_version)} prefix="Pkg v" />}
          footer={
            <Button
              variant="primary"
              disabled={!selectedPlan || !isDemoFlow(id) || task.waiting_reason !== "confirm_package" || confirm.isPending}
              onClick={() => selectedPlan && confirm.mutate({
                reviewed: draft.reference,
                expected_revision: task.revision,
                selected_candidate_ids: [selectedPlan.candidate_id],
              })}
              className="w-full"
            >
              确认资料包并开始实验
              <ArrowRight className="h-4 w-4" aria-hidden="true" />
            </Button>
          }
        >
          <div className="space-y-4">
            <div className="rounded-lg border border-[#202737] bg-[#151A25] p-3">
              <div className="flex items-center justify-between gap-2 text-xs">
                <span className="text-[#8B94A8]">当前选定方案</span>
                <span className="truncate font-medium text-[#F3F4F6]">
                  {selectedPlan?.title ?? "请选择候选方案"}
                </span>
              </div>
            </div>

            <div>
              <div className="mb-2 flex items-center justify-between">
                <h3 className="text-xs font-semibold text-[#E5E7EB]">
                  冻结验证判据 (Oracle)
                </h3>
                <span className="rounded border border-[#262F42] bg-[#151A26] px-1.5 py-0.5 font-mono text-[10px] text-[#9CA3B4]">
                  {task.package_version ? "已冻结" : "待冻结"}
                </span>
              </div>
              <ul className="space-y-1.5 rounded-lg border border-[#202737] bg-[#0F131C] p-3 text-xs text-[#D4DCEB]">
                {draft.verification_oracle.acceptance_assertions.map((assertion) => (
                  <li key={assertion} className="flex items-center gap-2">
                    <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-400" aria-hidden="true" />
                    {assertion}
                  </li>
                ))}
              </ul>
            </div>

            <div>
              <h3 className="mb-2 text-xs font-semibold text-[#E5E7EB]">
                环境与安全边界（示例）
              </h3>
              <dl className="divide-y divide-[#1C2230] rounded-lg border border-[#202737] bg-[#151A25] text-xs">
                {[
                  ["运行镜像", draft.environment_spec.base_image],
                  ["网络权限", draft.execution_scope.setup_network_hosts.join("、") || "离线"],
                  ["写入边界", draft.execution_scope.writable_paths.join("、") || "只读"],
                  ["执行时限", `${draft.budget.max_execution_ms / 1000} 秒`],
                  ["Token 上限", draft.budget.max_tokens],
                ].map(([label, val]) => (
                  <div
                    key={label}
                    className="flex items-center justify-between gap-2 px-3 py-2"
                  >
                    <dt className="text-[#8B94A8]">{label}</dt>
                    <dd className="font-mono text-[11px] text-[#E5E7EB]">
                      {val}
                    </dd>
                  </div>
                ))}
              </dl>
            </div>
            {confirm.isError && <ErrorNotice message={confirm.error.message} />}
          </div>
        </Panel>
      </div>
    </div>
  );
}

function Execution() {
  const task = useOutletContext<Schema["TaskDetail"]>();
  const { id } = task;
  const client = useQueryClient();
  const advance = useDemoAdvance(task);
  const [live, setLive] = useState<TaskEvent[]>([]);
  const [connection, setConnection] = useState("尚未开始");
  const [afterSeq, setAfterSeq] = useState<number | null>(null);

  const history = useInfiniteQuery({
    queryKey: ["events", id],
    queryFn: ({ pageParam }) => api.events(id, pageParam),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (page) => page.next_cursor ?? undefined,
  });
  const progress = useQuery({ queryKey: ["progress", id], queryFn: () => api.progress(id) });

  useEffect(() => {
    if (afterSeq === null) return;
    const source = new EventSource(api.eventStreamUrl(id, afterSeq));
    source.onopen = () => setConnection("已连接");
    source.onmessage = (event) => {
      try {
        const item = JSON.parse(event.data) as TaskEvent;
        setLive((previous) => mergeEvents(previous, [item]));
        if (item.type === "execution.stage_changed") {
          void client.invalidateQueries({ queryKey: ["progress", id] });
        }
      } catch {
        setConnection("事件解析失败");
        source.close();
      }
    };
    source.addEventListener("demo-end", () => {
      source.close();
      setConnection("演示已结束");
      void client.invalidateQueries({ queryKey: ["events", id] });
    });
    source.onerror = () => {
      setConnection(
        source.readyState === EventSource.CLOSED ? "连接失败" : "等待重连",
      );
    };
    return () => source.close();
  }, [afterSeq, client, id]);

  const historyEvents = history.data?.pages.flatMap((page) => page.items) ?? [];
  const events = mergeEvents(historyEvents, live);

  const pipeline = [
    { num: "01", label: "环境准备", stage: "environment_setup" },
    { num: "02", label: "基线复现", stage: "baseline_reproduction" },
    { num: "03", label: "方案执行", stage: "solution_execution" },
    { num: "04", label: "独立验证", stage: "independent_verification" },
  ];
  const activeStage = pipeline.findIndex((step) => step.stage === progress.data?.stage);
  const finished = progress.data?.status === "FINISHED";
  const canControl = isDemoFlow(id) && (task.status === "EXECUTING" || task.status === "PAUSED");

  return (
    <div className="space-y-5">
      {/* 4-Stage Pipeline Bar */}
      <div className="grid grid-cols-2 gap-2 rounded-xl border border-[#1F2533] bg-[#11151E] p-2 lg:grid-cols-4">
        {pipeline.map((step, index) => {
          const done = finished || index < activeStage;
          const active = !finished && index === activeStage;
          return (
            <div
              key={step.num}
              aria-current={active ? "step" : undefined}
              className={`flex items-center gap-2.5 rounded-lg border px-3 py-2.5 text-xs font-medium transition-colors ${
                active
                  ? "border-indigo-400/40 bg-indigo-500/12 text-[#F3F4F6]"
                  : done
                    ? "border-emerald-500/20 bg-emerald-500/6 text-emerald-200"
                    : "border-transparent bg-[#0D1017] text-[#7C859B]"
              }`}
            >
              {done ? (
                <CheckCircle2
                  className="h-4 w-4 shrink-0 text-emerald-400"
                  aria-hidden="true"
                />
              ) : active ? (
                <span className="relative flex h-4 w-4 shrink-0 items-center justify-center">
                  {task.status === "EXECUTING" && <span className="absolute h-3 w-3 animate-ping rounded-full bg-indigo-400/60" />}
                  <span className="relative h-2 w-2 rounded-full bg-indigo-400" />
                </span>
              ) : (
                <Circle
                  className="h-4 w-4 shrink-0 text-[#454E63]"
                  aria-hidden="true"
                />
              )}
              <span className="font-mono text-[10px] opacity-70">{step.num}</span>
              <span>{step.label}</span>
            </div>
          );
        })}
      </div>
      {progress.isError && (
        <ErrorNotice message={progress.error.message} retry={() => void progress.refetch()} />
      )}
      {advance.isError && <ErrorNotice message={advance.error.message} />}

      {/* Main 3-Zone Execution Grid */}
      <div className="grid grid-cols-1 gap-5 xl:grid-cols-[1.35fr_1fr_0.72fr]">
        {/* Terminal Console */}
        <div className="space-y-3">
          {history.isError && (
            <ErrorNotice
              message={history.error.message}
              retry={() => void history.refetch()}
            />
          )}
          <TerminalLogViewer
            lines={events.filter((event) => event.type === "log").map(
              (event) => `[${event.seq}] ${event.payload.message}`,
            )}
            statusText={`事件流：${connection}`}
            isLive={connection === "已连接" || connection === "连接中"}
            footer={
              <>
                {history.hasNextPage && (
                  <Button
                    size="sm"
                    onClick={() => void history.fetchNextPage()}
                    disabled={history.isFetchingNextPage}
                  >
                    加载下一页历史
                  </Button>
                )}
                {history.isSuccess &&
                  !history.hasNextPage &&
                  afterSeq === null && (
                    <Button
                      variant="primary"
                      size="sm"
                      onClick={() => {
                        setConnection("连接中");
                        setAfterSeq(historyEvents.at(-1)?.seq ?? 0);
                      }}
                    >
                      <Radio className="h-3.5 w-3.5" aria-hidden="true" />
                      播放实时日志演示
                    </Button>
                  )}
              </>
            }
          />
        </div>

        {/* Workspace Diff */}
        <Panel
          title="工作区改动"
          subtitle="Unified Diff · 示例补丁"
          icon={<FileCode2 className="h-4 w-4" />}
          noPadding
          headerRight={
            <div className="flex items-center gap-1.5">
              {canControl && (
                <Button size="sm" disabled={advance.isPending}
                  onClick={() => advance.mutate(task.status === "PAUSED" ? "resume" : "pause")}>
                  {task.status === "PAUSED" ? <Play className="h-3.5 w-3.5" /> : <Pause className="h-3.5 w-3.5" />}
                  {task.status === "PAUSED" ? "恢复实验" : "暂停实验"}
                </Button>
              )}
              <Button variant="danger" size="sm" disabled title="M1 接入取消">
                <Square className="h-3 w-3" aria-hidden="true" />
                取消
              </Button>
            </div>
          }
        >
          <div className="p-3">
            <CodeDiffViewer
              diff={
                  '--- a/reproduce.py\n+++ b/reproduce.py\n@@ -1,3 +1,3 @@\n import pandas as pd\n def load_csv(path):\n-    return pd.read_csv(path)\n+    return pd.read_csv(path, dtype={"id": "Int64"})'
              }
            />
          </div>
          {canControl && task.status === "EXECUTING" && (
            <div className="border-t border-border p-3">
              <Button size="sm" disabled={advance.isPending} onClick={() => advance.mutate("complete")}>
                <CheckCircle2 className="h-3.5 w-3.5" aria-hidden="true" />
                完成演示实验
              </Button>
            </div>
          )}
        </Panel>

        {/* Resource & Lease Telemetry */}
        <Panel
          title="资源与租约"
          subtitle="M1/M2 接入真实遥测"
          accentBar
          icon={<Cpu className="h-4 w-4" />}
        >
          <div className="space-y-4">
            {[
              { label: "CPU 配额", value: "待接入", pct: 22 },
              { label: "内存占用", value: "待接入", pct: 30 },
              { label: "Token 用量", value: "待接入", pct: 28 },
            ].map((item) => (
              <div key={item.label} className="space-y-1.5">
                <div className="flex items-center justify-between text-xs">
                  <span className="text-[#9CA3B4]">{item.label}</span>
                  <span className="font-mono text-[11px] text-[#7C859B] tabular-nums">
                    {item.value}
                  </span>
                </div>
                <div className="h-1.5 w-full overflow-hidden rounded-full bg-[#1B2232]">
                  <div
                    className="h-full rounded-full bg-indigo-500/45"
                    style={{ width: `${item.pct}%` }}
                  />
                </div>
              </div>
            ))}

            <div className="space-y-2 border-t border-[#1C2230] pt-3 text-xs">
              <div className="flex items-center justify-between">
                <span className="text-[#8B94A8]">剩余时限</span>
                <span className="font-mono text-[#CBD5E1] tabular-nums">—</span>
              </div>
              <div className="flex items-center justify-between">
                <span className="inline-flex items-center gap-1.5 text-[#8B94A8]">
                  <HeartPulse
                    className="h-3.5 w-3.5 text-emerald-400"
                    aria-hidden="true"
                  />
                  Worker 心跳
                </span>
                <span className="rounded-full border border-[#252D40] bg-[#151A26] px-2 py-0.5 text-[10px] text-[#9CA3B4]">
                  待接入
                </span>
              </div>
            </div>
          </div>
        </Panel>
      </div>
    </div>
  );
}

function Report() {
  const task = useOutletContext<Schema["TaskDetail"]>();
  const runId = task.status === "COMPLETED" ? task.latest_run_id : null;
  const query = useQuery({
    queryKey: ["report", task.id, runId],
    queryFn: runId ? () => api.report(task.id, runId) : skipToken,
  });
  const download = useMutation({
    mutationFn: (file: { artifactId: string } | { runId: string }) =>
      "artifactId" in file ? api.downloadArtifact(task.id, file.artifactId)
        : api.downloadPackage(task.id, file.runId),
  });
  const [previewVerdict, setPreviewVerdict] = useState<Verdict>(
    "VERIFIED_CONDITIONAL",
  );
  if (runId && query.isPending) return <Skeleton />;
  if (query.isError) {
    return <ErrorNotice message={query.error.message} retry={() => void query.refetch()} />;
  }
  const report = query.data;
  const verification = report?.verification;
  const verdict = verification?.verdict ?? previewVerdict;
  const tone = statusTone(verdict);
  const heroBorder = {
    success: "border-l-emerald-400 bg-emerald-500/[0.05]",
    danger: "border-l-rose-400 bg-rose-500/[0.05]",
    warning: "border-l-amber-400 bg-amber-500/[0.05]",
    info: "border-l-indigo-400 bg-indigo-500/[0.05]",
    neutral: "border-l-slate-400 bg-slate-500/[0.05]",
  }[tone];
  const stageLabels: Record<Schema["VerificationStage"]["status"], string> = {
    NOT_RUN: "未运行",
    PASSED: "通过",
    FAILED: "失败",
    INCONCLUSIVE: "证据不足",
  };
  const baseline = verification?.baseline_reproduction.assertions ?? [];
  const fix = verification?.fix_verification.assertions ?? [];
  const assertionIds = [...new Set([...baseline, ...fix].map(({ assertion_id }) => assertion_id))];

  return (
    <div className="space-y-5">
      {/* Verdict Hero Card with Interactive 5-Verdict Previewer */}
      <section
        className={`rounded-xl border border-[#1F2533] border-l-4 p-5 ${heroBorder}`}
      >
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="space-y-1.5">
            <div className="flex flex-wrap items-center gap-2.5">
              <StatusBadge status={verdict} size="md" />
              <span className="font-mono text-[11px] text-[#7C859B]">
                {report ? `Mock 验证报告 · ${report.run_id}` : "尚无报告 · 裁决样式预览"}
              </span>
            </div>
            <h2 className="text-lg font-semibold text-[#F3F4F6]">
              {verdictLabels[verdict]}
            </h2>
            <p className="max-w-2xl text-xs leading-relaxed text-[#A1A9BC]">
              {verdictDescriptions[verdict]}
            </p>
          </div>
        </div>

        {!report && <div className="mt-4 flex flex-wrap items-center gap-1.5 border-t border-white/[0.06] pt-3">
          <span className="mr-1 text-[11px] text-[#7C859B]">切换预览 5 种裁决：</span>
          {(Object.keys(verdictLabels) as Verdict[]).map((verdict) => {
            const active = verdict === previewVerdict;
            return (
              <button
                key={verdict}
                type="button"
                onClick={() => setPreviewVerdict(verdict)}
                className={`rounded-lg border px-2.5 py-1 text-[11px] font-medium transition-colors ${
                  active
                    ? "border-indigo-400/50 bg-indigo-500/20 text-[#F3F4F6]"
                    : "border-[#252D40] bg-[#11151E] text-[#9CA3B4] hover:border-[#34405B] hover:text-[#E5E7EB]"
                }`}
              >
                {verdictLabels[verdict]}
              </button>
            );
          })}
        </div>}
      </section>

      <div className="grid grid-cols-1 gap-5 lg:grid-cols-[1.35fr_0.85fr]">
        {/* Left: Three-Stage Checks & Baseline Comparison */}
        <div className="space-y-5">
          <Panel
            title="三段式验证"
            subtitle="环境准备 → 原始故障复现 → 独立验证"
            accentBar
          >
            <ol className="divide-y divide-[#1C2230]">
              {[
                {
                  step: "01",
                  name: "环境准备",
                  desc: "拉起隔离镜像并校验依赖版本",
                  result: verification?.environment_setup,
                },
                {
                  step: "02",
                  name: "原始故障复现",
                  desc: "冻结基线堆栈与失败输出证据",
                  result: verification?.baseline_reproduction,
                },
                {
                  step: "03",
                  name: "独立验证",
                  desc: "以冻结 Oracle 逐项校验修复结果",
                  result: verification?.fix_verification,
                },
              ].map((item) => (
                <li
                  key={item.step}
                  className="flex items-center justify-between gap-4 py-3 first:pt-0 last:pb-0"
                >
                  <div className="flex items-center gap-3">
                    <span className="font-mono text-xs text-[#6E778D]">
                      {item.step}
                    </span>
                    <div>
                      <p className="text-[13px] font-medium text-[#E5E7EB]">
                        {item.name}
                      </p>
                      <p className="text-[11px] text-[#7C859B]">{item.desc}</p>
                    </div>
                  </div>
                  <span className="rounded-md border border-[#242C3E] bg-[#151A26] px-2 py-0.5 text-[11px] text-[#9CA3B4]">
                    {item.result ? stageLabels[item.result.status] : "待验证"}
                  </span>
                </li>
              ))}
            </ol>
          </Panel>

          <Panel
            title="基线与修复断言对照"
            subtitle="原始基线与应用方案后的观测值"
            noPadding
          >
            <div className="overflow-x-auto">
              <table className="w-full border-collapse text-left text-xs">
                <thead>
                  <tr className="border-b border-[#1C2230] bg-[#0E121A] text-[11px] text-[#7C859B]">
                    <th className="px-4 py-2.5 font-medium">验收项目</th>
                    <th className="px-4 py-2.5 font-medium">原始基线</th>
                    <th className="px-4 py-2.5 font-medium">应用方案后</th>
                    <th className="px-4 py-2.5 font-medium text-right">状态</th>
                  </tr>
                </thead>
                <tbody className="divide-y divide-[#1A202D]">
                  {assertionIds.map((name) => {
                    const before = baseline.find((item) => item.assertion_id === name);
                    const after = fix.find((item) => item.assertion_id === name);
                    return (
                    <tr key={name} className="hover:bg-[#151A26]">
                      <td className="px-4 py-2.5 font-medium text-[#E5E7EB]">
                        {name}
                      </td>
                      <td className="px-4 py-2.5 font-mono text-rose-300/90">
                        {before?.observed ?? "—"}
                      </td>
                      <td className="px-4 py-2.5 font-mono text-emerald-300">
                        {after?.observed ?? "—"}
                      </td>
                      <td className="px-4 py-2.5 text-right">
                        <span className="rounded-full border border-[#242C3E] bg-[#151A26] px-2 py-0.5 text-[10px] text-[#9CA3B4]">
                          {after ? after.passed ? "通过" : "失败" : "—"}
                        </span>
                      </td>
                    </tr>
                    );
                  })}
                  {assertionIds.length === 0 && (
                    <tr><td colSpan={4} className="px-4 py-3 text-ink-muted">暂无断言结果</td></tr>
                  )}
                </tbody>
              </table>
            </div>
          </Panel>
        </div>

        {/* Right: Experiment Metadata & Artifacts */}
        <Panel
          title="实验记录与复现材料"
          subtitle="Run / Oracle 溯源与工件包"
          accentBar
          icon={<HardDrive className="h-4 w-4" />}
          footer={
            <Button
              variant="primary"
              disabled={!report?.reproduction_package || download.isPending}
              onClick={() => runId && download.mutate({ runId })}
              className="w-full"
            >
              <Download className="h-4 w-4" aria-hidden="true" />
              下载复现包 (.zip)
            </Button>
          }
        >
          <div className="space-y-4">
            <div className="rounded-lg border border-[#202737] bg-[#151A25] p-3 text-xs">
              <p className="font-medium text-[#E5E7EB]">适用范围与未验证边界</p>
              <ul className="mt-1 space-y-1 leading-relaxed text-[#8B94A8]">
                {(verification ? [...verification.conditions, ...verification.unverified_boundaries]
                  : ["暂无验证结果"]).map((line) => <li key={line}>{line}</li>)}
              </ul>
            </div>

            <div>
              <h3 className="mb-2 text-xs font-semibold text-[#E5E7EB]">
                复现工件清单
              </h3>
              <ul className="divide-y divide-[#1C2230] rounded-lg border border-[#202737] bg-[#141925]">
                {report?.artifacts.map((file) => (
                  <li
                    key={file.artifact_id}
                    className="flex items-center justify-between gap-2 px-3 py-2 text-xs"
                  >
                    <span className="inline-flex items-center gap-2 font-mono text-[11px] text-[#CBD5E1]">
                      <FileText
                        className="h-3.5 w-3.5 text-[#7C859B]"
                        aria-hidden="true"
                      />
                      {file.artifact_id}
                    </span>
                    <Button size="sm" disabled={download.isPending}
                      onClick={() => download.mutate({ artifactId: file.artifact_id })}>
                      下载 {file.artifact_id}
                    </Button>
                  </li>
                ))}
                {!report?.artifacts.length && <li className="px-3 py-2 text-xs text-ink-muted">暂无工件</li>}
              </ul>
            </div>
            {download.isError && <ErrorNotice message={download.error.message} />}
          </div>
        </Panel>
      </div>
    </div>
  );
}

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
