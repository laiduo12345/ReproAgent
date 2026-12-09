import { useEffect, useRef, useState } from "react";
import {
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
  FileSpreadsheet,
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
  useParams,
} from "react-router-dom";
import { api, isMock } from "./api/client";
import {
  mergeEvents,
  taskStatuses,
  type DemoTask,
  type DemoTaskDetail,
  type TaskEvent,
  type TaskStatus,
  type Verdict,
} from "./api/demo";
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

export function taskPath(task: DemoTask) {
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
  return `/tasks/${task.id}/${stage}`;
}

function taskActionLabel(task: DemoTask): string {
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

function activeStageKey(task: DemoTask): "chat" | "research" | "execution" | "report" {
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
    queryFn: api.tasks,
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
                const active = location.pathname.startsWith(`/tasks/${task.id}/`);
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
  const query = useQuery({
    queryKey: ["tasks"],
    queryFn: api.tasks,
    enabled: isMock,
  });
  const { search, status, setSearch, setStatus } = useWorkspace();
  const keyword = search.trim().toLowerCase();
  const tasks = query.data ?? [];
  const filtered = tasks.filter(
    (task) =>
      (task.title.toLowerCase().includes(keyword) ||
        task.id.toLowerCase().includes(keyword)) &&
      (!status || task.status === status),
  );

  const waitingCount = tasks.filter(
    (t) =>
      t.waiting_reason === "confirm_goal" ||
      t.waiting_reason === "confirm_package",
  ).length;
  const executingCount = tasks.filter((t) => t.status === "EXECUTING").length;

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
                  {waitingCount}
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
                  {executingCount}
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
                  —
                </strong>
              </div>
              <p className="mt-1.5 text-[11px] text-[#7C859B]">
                等待 Run 调度契约接入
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
                  —
                </strong>
              </div>
              <div className="mt-2.5 h-1.5 w-full overflow-hidden rounded-full bg-[#1A202E]">
                <div className="h-full w-1/4 rounded-full bg-indigo-500/40" />
              </div>
              <p className="mt-1.5 text-[11px] text-[#7C859B]">
                等待本地资源配额契约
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
                  {taskStatuses.map((value) => (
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

function DemoFlowAdvanceButton({ task }: { task: DemoTaskDetail }) {
  const client = useQueryClient();
  const navigate = useNavigate();
  const location = useLocation();
  const advance = useMutation({
    mutationFn: () => api.advanceDemo(task.id, task.revision),
    onSuccess: (updated) => {
      client.setQueryData(["task", task.id], updated);
      void client.invalidateQueries({ queryKey: ["tasks"] });
      const destination = taskPath(updated);
      if (destination !== location.pathname) navigate(destination);
    },
    onError: () => void client.invalidateQueries({ queryKey: ["task", task.id] }),
  });

  if (!task.demo_next_action && !advance.isError) return null;

  return (
    <div className="flex flex-col items-end gap-2">
      {task.demo_next_action && (
        <Button
          variant="primary"
          size="sm"
          disabled={advance.isPending}
          onClick={() => advance.mutate()}
        >
          <Play className="h-3.5 w-3.5" aria-hidden="true" />
          演示推进：{task.demo_next_action}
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
                to={`/tasks/${id}/${key}`}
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

      <Outlet key={`stage:${id}`} />
    </div>
  );
}

function Chat() {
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
          <div className="space-y-2.5">
            <div className="rounded-xl border border-[#262E42] bg-[#131823] p-2.5 transition-colors focus-within:border-indigo-400/50">
              <textarea
                disabled
                rows={3}
                placeholder="补充问题现象、报错堆栈、环境版本或粘贴公开 Issue URL（M1 接入发送）…"
                className="w-full resize-none bg-transparent text-[13px] leading-relaxed text-[#E5E7EB] placeholder:text-[#6E778D] focus:outline-none"
              />
              <div className="mt-2 flex items-center justify-between gap-2 border-t border-[#1D2434] pt-2">
                <span className="text-[11px] text-[#7C859B]">
                  支持拖拽样本文件或粘贴 GitHub / SO 链接
                </span>
                <Button variant="primary" size="sm" disabled>
                  <Send className="h-3.5 w-3.5" aria-hidden="true" />
                  发送 · 待接入
                </Button>
              </div>
            </div>
          </div>
        }
      >
        <div className="space-y-4">
          {/* User Message */}
          <div className="flex justify-end">
            <div className="max-w-[88%] space-y-2 rounded-2xl rounded-tr-sm border border-indigo-400/25 bg-indigo-500/12 px-4 py-3">
              <div className="flex items-center justify-between gap-4 text-[11px] text-indigo-200/80">
                <span className="inline-flex items-center gap-1.5 font-medium">
                  <User className="h-3 w-3" aria-hidden="true" />
                  你 · 示例输入
                </span>
                <span className="font-mono text-[10px] tabular-nums">11:16</span>
              </div>
              <p className="text-[13px] leading-relaxed text-[#F3F4F6]">
                CSV 列包含空值，转换为整数时失败（
                <code className="rounded bg-black/30 px-1.5 py-0.5 font-mono text-[12px] text-indigo-200">
                  ValueError: cannot convert float NaN to integer
                </code>
                ），希望保留空值并正常读取为整数列。
              </p>
              <div className="inline-flex items-center gap-2 rounded-lg border border-indigo-400/25 bg-[#101420] px-2.5 py-1.5 text-xs text-[#D1D5DB]">
                <FileSpreadsheet
                  className="h-3.5 w-3.5 text-emerald-400"
                  aria-hidden="true"
                />
                <span className="font-mono text-[11px]">sample.csv</span>
                <span className="text-[10px] text-[#7C859B]">样例附件</span>
              </div>
            </div>
          </div>

          {/* Research Agent Message */}
          <div className="flex items-start gap-3">
            <span className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border border-indigo-400/30 bg-indigo-500/15 text-indigo-300">
              <Bot className="h-4 w-4" aria-hidden="true" />
            </span>
            <div className="min-w-0 flex-1 space-y-2.5">
              <div className="flex items-center gap-2 text-[11px] text-[#8B94A8]">
                <span className="font-medium text-[#E5E7EB]">Research Agent</span>
                <span>·</span>
                <span>示例回复</span>
              </div>
              <div className="rounded-xl border border-[#22293A] bg-[#151A26] px-4 py-3 text-[13px] leading-relaxed text-[#D4DCEB]">
                <p>
                  已从你的描述提取核心现象与预期行为，并写入右侧目标卡片。为锁定精确的复现环境，请确认以下两点：
                </p>
                <div className="mt-3 rounded-lg border-l-2 border-amber-400 bg-amber-500/8 px-3 py-2 text-xs text-amber-100">
                  1. 缺失值是否期望保留为 pandas 的{" "}
                  <code className="font-mono text-amber-300">&lt;NA&gt;</code>？
                  <br />
                  2. 请补充当前 <code className="font-mono text-amber-300">pandas</code>{" "}
                  版本与完整报错堆栈。
                </div>
              </div>
            </div>
          </div>
        </div>
      </Panel>

      {/* Right: Structured Goal Card */}
      <Panel
        title="目标卡片"
        subtitle="确认后冻结版本并启动研究"
        accentBar
        icon={<Target className="h-4 w-4" />}
        headerRight={<VersionTag version={1} />}
        footer={
          <div className="flex items-center justify-between gap-2.5">
            <Button size="sm" disabled title="M1 接入草稿保存">
              保存草稿
            </Button>
            <Button
              variant="primary"
              size="sm"
              disabled
              title="M1 接入目标确认"
              className="flex-1 sm:flex-initial"
            >
              确认目标并开始研究
              <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
            </Button>
          </div>
        }
      >
        <div className="space-y-3">
          <div className="rounded-lg border border-[#202737] bg-[#151A25] p-3">
            <div className="mb-1.5 flex items-center justify-between gap-2">
              <span className="text-xs font-semibold text-[#E5E7EB]">
                问题现象
              </span>
              <FactLevelTag level="confirmed" />
            </div>
            <p className="text-[13px] text-[#D4DCEB]">
              含空值的 CSV 列无法直接转换为{" "}
              <code className="rounded bg-[#0C0F16] px-1.5 py-0.5 font-mono text-[11px] text-rose-300">
                int
              </code>
              。
            </p>
            <p className="mt-1.5 font-mono text-[11px] text-[#7C859B]">
              来源：用户示例输入
            </p>
          </div>

          <div className="rounded-lg border border-[#202737] bg-[#151A25] p-3">
            <div className="mb-1.5 flex items-center justify-between gap-2">
              <span className="text-xs font-semibold text-[#E5E7EB]">
                预期行为与验收标准
              </span>
              <FactLevelTag level="confirmed" />
            </div>
            <ul className="space-y-1 text-xs text-[#D4DCEB]">
              <li className="flex items-center gap-2">
                <CheckCircle2
                  className="h-3.5 w-3.5 shrink-0 text-emerald-400"
                  aria-hidden="true"
                />
                保留缺失值，得到可空整数列（Int64）
              </li>
              <li className="flex items-center gap-2">
                <CheckCircle2
                  className="h-3.5 w-3.5 shrink-0 text-emerald-400"
                  aria-hidden="true"
                />
                非空整数值与原始输入完全一致
              </li>
            </ul>
            <p className="mt-1.5 font-mono text-[11px] text-[#7C859B]">
              来源：用户示例输入
            </p>
          </div>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <div className="rounded-lg border border-[#202737] bg-[#151A25] p-3">
              <div className="mb-1.5 flex items-center justify-between gap-2">
                <span className="text-xs font-semibold text-[#E5E7EB]">
                  运行环境
                </span>
                <FactLevelTag level="inferred" />
              </div>
              <div className="flex flex-wrap gap-1.5">
                <span className="rounded border border-[#2A3348] bg-[#0F131C] px-2 py-0.5 font-mono text-[11px] text-[#D4DCEB]">
                  Python
                </span>
                <span className="rounded border border-[#2A3348] bg-[#0F131C] px-2 py-0.5 font-mono text-[11px] text-[#D4DCEB]">
                  pandas
                </span>
              </div>
              <p className="mt-1.5 text-[11px] text-[#7C859B]">
                依据：问题上下文推断
              </p>
            </div>

            <div className="rounded-lg border border-[#202737] bg-[#151A25] p-3">
              <div className="mb-1.5 flex items-center justify-between gap-2">
                <span className="text-xs font-semibold text-[#E5E7EB]">
                  版本与样本
                </span>
                <FactLevelTag level="unknown" />
              </div>
              <p className="text-xs text-[#9CA3B4]">
                待补充 pandas 版本与最小复现样本
              </p>
            </div>
          </div>

          <div className="rounded-lg border border-[#1E2535] bg-[#0F131B] px-3 py-2.5 text-[11px] text-[#8B94A8]">
            <span className="font-medium text-[#CBD5E1]">四维预算：</span>
            搜索轮次、方案迭代、执行时限与 Token / 费用上限将在 M1 开放配置。
          </div>
        </div>
      </Panel>
    </div>
  );
}

const sampleSources = [
  {
    id: "src-1",
    tag: "来源 01",
    title: "pandas.read_csv 文档",
    summary: "支持通过 dtype 字典为指定列显式声明可空整数类型 Int64。",
  },
  {
    id: "src-2",
    tag: "来源 02",
    title: "Nullable integer data type",
    summary: "pandas 使用 pd.NA 表达缺失值，避免 NaN 强转 float64。",
  },
];

const samplePlans = [
  {
    id: "plan-1",
    title: "读取时显式指定 dtype={'id': 'Int64'}",
    desc: "在 read_csv 阶段直接应用可空整数类型，避免先转 float64 造成精度损失。",
    snippet: 'df = pd.read_csv(path, dtype={"id": "Int64"})',
    sources: ["src-1", "src-2"],
    badge: "Agent 推导示例",
  },
  {
    id: "plan-2",
    title: "读取后转换 astype('Int64')",
    desc: "保留现有读取链路，在清洗阶段对目标列执行可空整数转换。",
    snippet: 'df["id"] = df["id"].astype("Int64")',
    sources: ["src-2"],
    badge: "Agent 推导示例",
  },
];

function Research() {
  const [selectedPlanId, setSelectedPlanId] = useState(samplePlans[0].id);
  const [highlightedSourceId, setHighlightedSourceId] = useState<string | null>(
    null,
  );
  const selectedPlan =
    samplePlans.find((p) => p.id === selectedPlanId) ?? samplePlans[0];

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between gap-2 rounded-lg border border-[#22293A] bg-[#11151E] px-3.5 py-2 text-xs text-[#9CA3B4]">
        <span className="inline-flex items-center gap-2">
          <Sparkles className="h-3.5 w-3.5 text-indigo-400" aria-hidden="true" />
          交互预览：点击候选方案可切换右侧审阅内容，点击「来源」标签可联动高亮左侧证据（真实检索在 M1 接入）。
        </span>
      </div>

      <div className="grid grid-cols-1 gap-5 xl:grid-cols-[0.85fr_1.15fr_0.95fr]">
        {/* Left: Evidence Sources */}
        <Panel
          title="证据来源"
          subtitle="样例摘录 · 真实检索待接入"
          icon={<BookOpen className="h-4 w-4" />}
          headerRight={
            <span className="rounded bg-[#171C28] px-2 py-0.5 font-mono text-[11px] text-[#9CA3B4] tabular-nums">
              {sampleSources.length}
            </span>
          }
        >
          <div className="space-y-3">
            {sampleSources.map((src) => {
              const highlighted = highlightedSourceId === src.id;
              return (
                <button
                  key={src.id}
                  type="button"
                  onClick={() =>
                    setHighlightedSourceId(highlighted ? null : src.id)
                  }
                  className={`w-full rounded-xl border p-3 text-left transition-all ${
                    highlighted
                      ? "border-indigo-400/60 bg-indigo-500/12 shadow-[0_0_0_1px_rgba(129,140,248,0.25)]"
                      : "border-[#202737] bg-[#151A25] hover:border-[#2F3950]"
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-mono text-[10px] font-medium text-indigo-300">
                      {src.tag}
                    </span>
                    <span className="rounded bg-[#0E121A] px-1.5 py-0.5 text-[10px] text-[#7C859B]">
                      演示样例
                    </span>
                  </div>
                  <h3 className="mt-1.5 text-[13px] font-semibold text-[#F3F4F6]">
                    {src.title}
                  </h3>
                  <p className="mt-1 text-xs leading-relaxed text-[#9CA3B4]">
                    {src.summary}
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
          headerRight={<VersionTag version={1} />}
        >
          <div className="space-y-3">
            {samplePlans.map((plan) => {
              const selected = plan.id === selectedPlanId;
              return (
                <div
                  key={plan.id}
                  onClick={() => setSelectedPlanId(plan.id)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      setSelectedPlanId(plan.id);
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
                      {plan.badge}
                    </span>
                  </div>

                  <p className="mt-2 pl-6.5 text-xs leading-relaxed text-[#A1A9BC]">
                    {plan.desc}
                  </p>

                  <pre className="mt-3 overflow-x-auto rounded-lg border border-[#1E2536] bg-[#0B0E15] px-3 py-2 font-mono text-[12px] text-indigo-200">
                    {plan.snippet}
                  </pre>

                  <div className="mt-3 flex flex-wrap items-center justify-between gap-2">
                    <div className="flex items-center gap-1.5">
                      {plan.sources.map((srcId) => {
                        const src = sampleSources.find((s) => s.id === srcId);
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
                            {src.tag}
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
          headerRight={<VersionTag version={1} prefix="Pkg v" />}
          footer={
            <Button
              variant="primary"
              disabled
              title="M1 接入资料包确认"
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
                  {selectedPlan.title}
                </span>
              </div>
            </div>

            <div>
              <div className="mb-2 flex items-center justify-between">
                <h3 className="text-xs font-semibold text-[#E5E7EB]">
                  冻结验证判据 (Oracle)
                </h3>
                <span className="rounded border border-[#262F42] bg-[#151A26] px-1.5 py-0.5 font-mono text-[10px] text-[#9CA3B4]">
                  待冻结
                </span>
              </div>
              <ul className="space-y-1.5 rounded-lg border border-[#202737] bg-[#0F131C] p-3 text-xs text-[#D4DCEB]">
                <li className="flex items-center gap-2">
                  <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-400" />
                  列类型为可空整数 Int64
                </li>
                <li className="flex items-center gap-2">
                  <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-400" />
                  缺失值保留为 &lt;NA&gt;
                </li>
                <li className="flex items-center gap-2">
                  <CheckCircle2 className="h-3.5 w-3.5 shrink-0 text-emerald-400" />
                  非空值转换后与输入相等
                </li>
              </ul>
            </div>

            <div>
              <h3 className="mb-2 text-xs font-semibold text-[#E5E7EB]">
                环境与安全边界（示例）
              </h3>
              <dl className="divide-y divide-[#1C2230] rounded-lg border border-[#202737] bg-[#151A25] text-xs">
                {[
                  ["网络权限", "默认关闭（离线沙箱）"],
                  ["写入边界", "仅当前沙箱工作区"],
                  ["执行时限", "待后端预算契约"],
                  ["Token 上限", "待后端预算契约"],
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
          </div>
        </Panel>
      </div>
    </div>
  );
}

function Execution() {
  const { id = "" } = useParams();
  const client = useQueryClient();
  const [live, setLive] = useState<TaskEvent[]>([]);
  const [connection, setConnection] = useState("尚未开始");
  const [afterSeq, setAfterSeq] = useState<number | null>(null);

  const history = useInfiniteQuery({
    queryKey: ["events", id],
    queryFn: ({ pageParam }) => api.events(id, pageParam),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (page) => page.next_cursor ?? undefined,
  });

  useEffect(() => {
    if (afterSeq === null) return;
    const source = new EventSource(
      `/api/tasks/${encodeURIComponent(id)}/events/stream?after_seq=${afterSeq}`,
    );
    source.onopen = () => setConnection("已连接");
    source.onmessage = (event) => {
      try {
        const item = JSON.parse(event.data) as TaskEvent;
        setLive((previous) => mergeEvents(previous, [item]));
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

  const completedStages =
    events.length >= 8 ? 4 : events.length >= 6 ? 3 : events.length >= 4 ? 2 : 1;

  const pipeline = [
    { num: "01", label: "环境准备" },
    { num: "02", label: "基线复现" },
    { num: "03", label: "方案执行" },
    { num: "04", label: "独立验证" },
  ];

  return (
    <div className="space-y-5">
      {/* 4-Stage Pipeline Bar */}
      <div className="grid grid-cols-2 gap-2 rounded-xl border border-[#1F2533] bg-[#11151E] p-2 lg:grid-cols-4">
        {pipeline.map((step, index) => {
          const done = index < completedStages - 1;
          const active = index === completedStages - 1;
          return (
            <div
              key={step.num}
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
                  <span className="absolute h-3 w-3 animate-ping rounded-full bg-indigo-400/60" />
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
            lines={events.map(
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
              <Button size="sm" disabled title="M1 接入暂停">
                <Pause className="h-3.5 w-3.5" aria-hidden="true" />
                暂停
              </Button>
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
                '--- a/repro.py\n+++ b/repro.py\n@@ -1,4 +1,4 @@\n import pandas as pd\n def load_csv(path):\n-    return pd.read_csv(path)["value"].astype(int)\n+    return pd.read_csv(path)["value"].astype("Int64")'
              }
            />
          </div>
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
  const [previewVerdict, setPreviewVerdict] = useState<Verdict>(
    "VERIFIED_CONDITIONAL",
  );
  const tone = statusTone(previewVerdict);
  const heroBorder = {
    success: "border-l-emerald-400 bg-emerald-500/[0.05]",
    danger: "border-l-rose-400 bg-rose-500/[0.05]",
    warning: "border-l-amber-400 bg-amber-500/[0.05]",
    info: "border-l-indigo-400 bg-indigo-500/[0.05]",
    neutral: "border-l-slate-400 bg-slate-500/[0.05]",
  }[tone];

  return (
    <div className="space-y-5">
      {/* Verdict Hero Card with Interactive 5-Verdict Previewer */}
      <section
        className={`rounded-xl border border-[#1F2533] border-l-4 p-5 ${heroBorder}`}
      >
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div className="space-y-1.5">
            <div className="flex flex-wrap items-center gap-2.5">
              <StatusBadge status={previewVerdict} size="md" />
              <span className="font-mono text-[11px] text-[#7C859B]">
                组件裁决预览 · 真实报告在 M1 接入
              </span>
            </div>
            <h2 className="text-lg font-semibold text-[#F3F4F6]">
              {verdictLabels[previewVerdict]}
            </h2>
            <p className="max-w-2xl text-xs leading-relaxed text-[#A1A9BC]">
              {verdictDescriptions[previewVerdict]}
            </p>
          </div>
        </div>

        <div className="mt-4 flex flex-wrap items-center gap-1.5 border-t border-white/[0.06] pt-3">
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
        </div>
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
                },
                {
                  step: "02",
                  name: "原始故障复现",
                  desc: "冻结基线堆栈与失败输出证据",
                },
                {
                  step: "03",
                  name: "独立验证",
                  desc: "以冻结 Oracle 逐项校验修复结果",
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
                    待验证
                  </span>
                </li>
              ))}
            </ol>
          </Panel>

          <Panel
            title="基线与修复断言对照"
            subtitle="样式预览 · 真实断言结果由 Verifier 输出"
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
                  {[
                    ["id 数据类型", "float64", "Int64"],
                    ["缺失值表达", "NaN", "<NA>"],
                    ["非空整数值", "一致", "一致"],
                  ].map(([name, before, after]) => (
                    <tr key={name} className="hover:bg-[#151A26]">
                      <td className="px-4 py-2.5 font-medium text-[#E5E7EB]">
                        {name}
                      </td>
                      <td className="px-4 py-2.5 font-mono text-rose-300/90">
                        {before}
                      </td>
                      <td className="px-4 py-2.5 font-mono text-emerald-300">
                        {after}
                      </td>
                      <td className="px-4 py-2.5 text-right">
                        <span className="rounded-full border border-[#242C3E] bg-[#151A26] px-2 py-0.5 text-[10px] text-[#9CA3B4]">
                          待接入
                        </span>
                      </td>
                    </tr>
                  ))}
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
            <Button variant="primary" disabled className="w-full">
              <Download className="h-4 w-4" aria-hidden="true" />
              下载复现包 (.zip) · 待接入
            </Button>
          }
        >
          <div className="space-y-4">
            <div className="rounded-lg border border-[#202737] bg-[#151A25] p-3 text-xs">
              <p className="font-medium text-[#E5E7EB]">适用范围与未验证边界</p>
              <p className="mt-1 leading-relaxed text-[#8B94A8]">
                真实报告将在此列出适用的 Python/依赖版本范围、以及未覆盖的性能或并发边界。
              </p>
            </div>

            <div>
              <h3 className="mb-2 text-xs font-semibold text-[#E5E7EB]">
                复现工件清单（M1 接入）
              </h3>
              <ul className="divide-y divide-[#1C2230] rounded-lg border border-[#202737] bg-[#141925]">
                {[
                  "baseline.log",
                  "verification.json",
                  "changes.patch",
                  "run-manifest.json",
                ].map((file) => (
                  <li
                    key={file}
                    className="flex items-center justify-between gap-2 px-3 py-2 text-xs"
                  >
                    <span className="inline-flex items-center gap-2 font-mono text-[11px] text-[#CBD5E1]">
                      <FileText
                        className="h-3.5 w-3.5 text-[#7C859B]"
                        aria-hidden="true"
                      />
                      {file}
                    </span>
                    <span className="text-[11px] text-[#6E778D]">待生成</span>
                  </li>
                ))}
              </ul>
            </div>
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
              sessionKey={chatSessionKey}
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
