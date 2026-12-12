import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import {
  skipToken,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import {
  ArrowRight,
  BookOpen,
  Bot,
  Box,
  CheckCircle2,
  Circle,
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
  PanelLeftClose,
  PanelLeftOpen,
  PanelRight,
  Pause,
  Play,
  Radio,
  ShieldAlert,
  ShieldCheck,
  SlidersHorizontal,
  Sparkles,
  Square,
  Terminal,
  Trash2,
  WifiOff,
  X,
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
import { Dashboard } from "./Dashboard";
import { HomeChat, ManualOrchestratorModal } from "./HomeChat";
import { GoalConversation } from "./GoalConversation";
import { api, isMock } from "./api/client";
import {
  mergeEvents,
  type Schema,
  type TaskEvent,
  type TaskStatus,
  type Verdict,
} from "./api/contracts";
import { demoActions, isDemoFlow, type DemoAction } from "./api/demo";
import { taskPath } from "./api/task-navigation";
import {
  Button,
  CodeDiffViewer,
  EmptyState,
  ErrorNotice,
  Panel,
  Skeleton,
  StatusBadge,
  TerminalLogViewer,
  VersionTag,
  statusTone,
  verdictDescriptions,
  verdictLabels,
  waitingReasonLabels,
} from "./components";
import { useWorkspace } from "./store";

function activeStageKey(task: Schema["TaskSummary"]): "chat" | "research" | "execution" | "report" {
  const parts = taskPath(task).split("/");
  return (parts[3] as "chat" | "research" | "execution" | "report") ?? "chat";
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

function groupTasksByRecency(tasks: Schema["TaskSummary"][]) {
  const now = Date.now();
  const oneDay = 24 * 60 * 60 * 1000;
  const sevenDays = 7 * oneDay;
  const groups: { label: string; items: Schema["TaskSummary"][] }[] = [
    { label: "今天", items: [] },
    { label: "近 7 天", items: [] },
    { label: "更早", items: [] },
  ];

  for (const task of tasks) {
    const ts = Date.parse(task.updated_at);
    const diff = Number.isNaN(ts) ? Infinity : now - ts;
    if (diff < oneDay) groups[0].items.push(task);
    else if (diff < sevenDays) groups[1].items.push(task);
    else groups[2].items.push(task);
  }

  return groups.filter((group) => group.items.length > 0);
}

function PageScrollContainer({ children }: { children: ReactNode }) {
  const { sidebarOpen, toggleSidebar } = useWorkspace();
  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
      {!sidebarOpen && (
        <div className="hidden h-11 shrink-0 items-center border-b border-[#1A202D] px-4 md:flex">
          <button
            type="button"
            onClick={toggleSidebar}
            aria-label="展开侧边栏"
            title="展开侧边栏"
            className="inline-flex h-8 w-8 items-center justify-center rounded-lg text-[#8B94A8] transition-colors hover:bg-[#151A26] hover:text-[#F3F4F6]"
          >
            <PanelLeftOpen className="h-4 w-4" aria-hidden="true" />
          </button>
        </div>
      )}
      <div className="min-h-0 flex-1 overflow-y-auto">
        <div className="mx-auto w-full max-w-[1440px] px-4 py-5 sm:px-6 lg:px-8 lg:py-6">
          {children}
        </div>
      </div>
    </div>
  );
}

function SidebarContent({
  tasks,
  activeCount,
  apiOnline,
  healthPending,
  onNewChat,
  onNavigateItem,
  onCollapse,
  showCollapse = true,
}: {
  tasks: Schema["TaskSummary"][];
  activeCount: number;
  apiOnline: boolean;
  healthPending: boolean;
  onNewChat: () => void;
  onNavigateItem?: () => void;
  onCollapse: () => void;
  showCollapse?: boolean;
}) {
  const location = useLocation();
  const navigate = useNavigate();
  const client = useQueryClient();
  const grouped = useMemo(() => groupTasksByRecency(tasks), [tasks]);

  const deleteDraft = useMutation({
    mutationFn: (id: string) => api.deleteTask(id),
    onSuccess: (_data, deletedId) => {
      void client.invalidateQueries({ queryKey: ["tasks"] });
      void client.invalidateQueries({ queryKey: ["dashboard"] });
      client.removeQueries({ queryKey: ["task", deletedId] });
      client.removeQueries({ queryKey: ["messages", deletedId] });
      client.removeQueries({ queryKey: ["goal", deletedId] });
      if (location.pathname.startsWith(`/tasks/${encodeURIComponent(deletedId)}`)) {
        navigate("/", { replace: true });
      }
    },
  });

  return (
    <div className="flex h-full min-h-0 flex-col bg-[#0D1017]">
      {/* Brand + Collapse */}
      <div className="flex h-12 shrink-0 items-center justify-between gap-2 px-3.5">
        <Link
          to="/"
          onClick={() => {
            onNewChat();
            onNavigateItem?.();
          }}
          className="flex items-center gap-2 text-[14px] font-semibold tracking-[-0.02em] text-[#F3F4F6] transition-opacity hover:opacity-90"
        >
          <span className="flex h-7 w-7 items-center justify-center rounded-lg border border-indigo-400/30 bg-indigo-500/15 text-indigo-300 shadow-[inset_0_1px_0_rgba(255,255,255,0.12)]">
            <FlaskConical className="h-3.5 w-3.5" aria-hidden="true" />
          </span>
          <span>ReproAgent</span>
        </Link>
        {showCollapse && (
          <button
            type="button"
            onClick={onCollapse}
            aria-label="收起侧边栏"
            title="收起侧边栏"
            className="inline-flex h-7 w-7 items-center justify-center rounded-lg text-[#7C859B] transition-colors hover:bg-[#171D2B] hover:text-[#F3F4F6]"
          >
            <PanelLeftClose className="h-4 w-4" aria-hidden="true" />
          </button>
        )}
      </div>

      {/* Primary New Chat CTA */}
      <div className="shrink-0 px-3 pb-2.5 pt-1">
        <Button
          variant="secondary"
          size="sm"
          onClick={() => {
            onNewChat();
            onNavigateItem?.();
          }}
          className="w-full justify-start border-[#262E42] bg-[#141926] text-[#F3F4F6] hover:border-indigo-400/40 hover:bg-[#192032]"
        >
          <MessageSquarePlus
            className="h-3.5 w-3.5 text-indigo-300"
            aria-hidden="true"
          />
          <span>新对话</span>
        </Button>
      </div>

      {/* Compact Workspace Navigation */}
      <nav aria-label="主导航" className="shrink-0 space-y-0.5 px-3 pb-3">
        <NavLink
          to="/tasks"
          onClick={onNavigateItem}
          className={({ isActive }) =>
            `flex items-center justify-between gap-2 rounded-lg px-2.5 py-1.5 text-[13px] font-medium transition-colors ${
              isActive
                ? "bg-[#1A2030] text-[#F3F4F6]"
                : "text-[#9CA3B4] hover:bg-[#141925] hover:text-[#E5E7EB]"
            }`
          }
        >
          <span className="flex items-center gap-2.5">
            <LayoutGrid className="h-3.5 w-3.5 shrink-0 text-[#8B94A8]" aria-hidden="true" />
            <span>任务总览</span>
          </span>
          {activeCount > 0 && (
            <span className="rounded-full border border-indigo-400/30 bg-indigo-500/15 px-1.5 font-mono text-[10px] text-indigo-300 tabular-nums">
              {activeCount}
            </span>
          )}
        </NavLink>
        <NavLink
          to="/settings"
          onClick={onNavigateItem}
          className={({ isActive }) =>
            `flex items-center gap-2.5 rounded-lg px-2.5 py-1.5 text-[13px] font-medium transition-colors ${
              isActive
                ? "bg-[#1A2030] text-[#F3F4F6]"
                : "text-[#9CA3B4] hover:bg-[#141925] hover:text-[#E5E7EB]"
            }`
          }
        >
          <SlidersHorizontal
            className="h-3.5 w-3.5 shrink-0 text-[#8B94A8]"
            aria-hidden="true"
          />
          <span>资源与模型</span>
        </NavLink>
      </nav>

      {/* Scrollable Conversation History */}
      <div className="min-h-0 flex-1 overflow-y-auto border-t border-[#181E2B] px-3 py-3">
        {grouped.length === 0 ? (
          <p className="px-2 py-4 text-xs text-[#667085]">
            暂无历史会话，开始你的第一次排错对话。
          </p>
        ) : (
          <div className="space-y-4">
            {grouped.map((group) => (
              <div key={group.label}>
                <p className="mb-1.5 px-2 text-[10px] font-medium tracking-wider text-[#667085]">
                  {group.label}
                </p>
                <div className="space-y-0.5">
                  {group.items.map((task) => {
                    const active = location.pathname.startsWith(
                      `/tasks/${encodeURIComponent(task.id)}`,
                    );
                    const deletable =
                      task.status === "CREATED" ||
                      task.waiting_reason === "confirm_goal";
                    return (
                      <div
                        key={task.id}
                        className={`group flex items-center gap-1 rounded-lg transition-colors ${
                          active
                            ? "bg-[#192033] text-[#F3F4F6]"
                            : "text-[#9CA3B4] hover:bg-[#141925] hover:text-[#E5E7EB]"
                        }`}
                      >
                        <Link
                          to={taskPath(task)}
                          onClick={onNavigateItem}
                          title={task.title}
                          className="flex min-w-0 flex-1 items-center gap-2 px-2 py-1.5 text-[12.5px]"
                        >
                          <span
                            className={`h-1.5 w-1.5 shrink-0 rounded-full ${statusDotColor(task.status)}`}
                          />
                          <span className="truncate">{task.title}</span>
                        </Link>
                        {deletable && (
                          <button
                            type="button"
                            aria-label={`删除草稿 ${task.title}`}
                            title="删除未确认草稿"
                            disabled={deleteDraft.isPending}
                            onClick={() => deleteDraft.mutate(task.id)}
                            className="mr-1 inline-flex h-6 w-6 shrink-0 items-center justify-center rounded text-[#667085] opacity-0 transition-all hover:bg-rose-500/15 hover:text-rose-300 group-hover:opacity-100 focus-visible:opacity-100"
                          >
                            <Trash2 className="h-3 w-3" aria-hidden="true" />
                          </button>
                        )}
                      </div>
                    );
                  })}
                </div>
              </div>
            ))}
          </div>
        )}
      </div>

      {/* Minimal Status Footer */}
      <div className="shrink-0 border-t border-[#181E2B] px-3.5 py-2.5">
        <div
          role="status"
          className="flex items-center justify-between gap-2 text-[11px] text-[#8B94A8]"
        >
          <span className="inline-flex items-center gap-2">
            <span className="relative flex h-2 w-2 shrink-0">
              {(isMock || apiOnline) && (
                <span
                  className={`absolute inline-flex h-full w-full animate-ping rounded-full opacity-55 ${
                    isMock ? "bg-indigo-400" : "bg-emerald-400"
                  }`}
                />
              )}
              <span
                className={`relative inline-flex h-2 w-2 rounded-full ${
                  isMock
                    ? "bg-indigo-400"
                    : healthPending
                      ? "bg-amber-400"
                      : apiOnline
                        ? "bg-emerald-400"
                        : "bg-rose-400"
                }`}
              />
            </span>
            <span>
              {isMock
                ? "Mock 演示"
                : healthPending
                  ? "连接中…"
                  : apiOnline
                    ? "本地 API 已连接"
                    : "API 不可达"}
            </span>
          </span>
          <span className="font-mono text-[10px] text-[#667085]">LOCAL</span>
        </div>
      </div>
    </div>
  );
}

function Shell({
  onStartNewChat,
  manualCreateOpen,
  onCloseManualCreate,
}: {
  onStartNewChat: () => void;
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
    retry: false,
  });
  const location = useLocation();
  const navigate = useNavigate();
  const mainRef = useRef<HTMLElement>(null);
  const { sidebarOpen, setSidebarOpen } = useWorkspace();
  const [mobileMenuOpen, setMobileMenuOpen] = useState(false);

  useEffect(() => {
    mainRef.current?.focus();
  }, [location.pathname]);

  const tasks = tasksQuery.data ?? [];
  const activeCount = tasks.filter(
    (t) => t.status === "EXECUTING" || t.status === "WAITING_USER",
  ).length;
  const apiOnline = health.isSuccess && health.data.status === "ok";

  const handleNewChat = () => {
    onStartNewChat();
    if (location.pathname !== "/" || location.search) navigate("/");
  };

  return (
    <div className="flex h-dvh flex-col overflow-hidden bg-[#090B10] text-[#F3F4F6] md:flex-row">
      <a
        href="#main"
        className="sr-only focus:not-sr-only focus:fixed focus:left-4 focus:top-4 focus:z-50 focus:rounded-lg focus:border focus:border-indigo-400 focus:bg-[#11151E] focus:px-3.5 focus:py-2 focus:text-xs focus:font-medium focus:text-white"
      >
        跳转到主要内容
      </a>

      {/* Mobile Compact Top Header */}
      <header className="flex h-12 shrink-0 items-center justify-between border-b border-[#1A202D] bg-[#0D1017] px-3 md:hidden">
        <div className="flex items-center gap-2">
          <button
            type="button"
            aria-label="打开导航栏"
            onClick={() => setMobileMenuOpen(true)}
            className="inline-flex h-8 w-8 items-center justify-center rounded-lg text-[#9CA3B4] hover:bg-[#171D2B] hover:text-[#F3F4F6]"
          >
            <PanelLeftOpen className="h-4 w-4" aria-hidden="true" />
          </button>
          <Link
            to="/"
            onClick={handleNewChat}
            className="flex items-center gap-2 text-sm font-semibold text-[#F3F4F6]"
          >
            <FlaskConical className="h-4 w-4 text-indigo-300" aria-hidden="true" />
            <span>ReproAgent</span>
          </Link>
        </div>
        <button
          type="button"
          onClick={handleNewChat}
          aria-label="新对话"
          className="inline-flex h-8 items-center gap-1.5 rounded-lg border border-[#252D40] bg-[#141926] px-2.5 text-xs font-medium text-[#E5E7EB]"
        >
          <MessageSquarePlus className="h-3.5 w-3.5 text-indigo-300" aria-hidden="true" />
          新对话
        </button>
      </header>

      {/* Mobile Sidebar Drawer */}
      {mobileMenuOpen && (
        <div
          className="fixed inset-0 z-50 flex bg-black/65 backdrop-blur-xs md:hidden"
          onClick={() => setMobileMenuOpen(false)}
        >
          <aside
            className="relative h-full w-68 border-r border-[#1A202D]"
            onClick={(e) => e.stopPropagation()}
          >
            <SidebarContent
              tasks={tasks}
              activeCount={activeCount}
              apiOnline={apiOnline}
              healthPending={health.isPending}
              onNewChat={handleNewChat}
              onNavigateItem={() => setMobileMenuOpen(false)}
              onCollapse={() => setMobileMenuOpen(false)}
              showCollapse={false}
            />
            <button
              type="button"
              aria-label="关闭导航栏"
              onClick={() => setMobileMenuOpen(false)}
              className="absolute right-3 top-2.5 inline-flex h-7 w-7 items-center justify-center rounded-lg text-[#8B94A8] hover:bg-[#171D2B] hover:text-[#F3F4F6]"
            >
              <X className="h-4 w-4" />
            </button>
          </aside>
        </div>
      )}

      {/* Desktop Collapsible Sidebar Rail */}
      {sidebarOpen && (
        <aside className="hidden h-full w-64 shrink-0 border-r border-[#1A202D] md:flex md:flex-col">
          <SidebarContent
            tasks={tasks}
            activeCount={activeCount}
            apiOnline={apiOnline}
            healthPending={health.isPending}
            onNewChat={handleNewChat}
            onCollapse={() => setSidebarOpen(false)}
          />
        </aside>
      )}

      {/* Main Viewport Canvas */}
      <main
        id="main"
        ref={mainRef}
        tabIndex={-1}
        className="workspace-glow flex min-h-0 min-w-0 flex-1 flex-col overflow-hidden"
      >
        <Outlet />
      </main>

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
      此阶段的真实前端流程将在后续独立 Issue 中接入。运行{" "}
      <code className="rounded bg-[#171C28] px-1.5 py-0.5 font-mono text-[11px] text-indigo-300">
        npm run dev:mock
      </code>{" "}
      可浏览完整深色工作台演示。
    </EmptyState>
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
  const location = useLocation();
  const { sidebarOpen, toggleSidebar, goalPanelOpen, toggleGoalPanel } =
    useWorkspace();
  const query = useQuery({
    queryKey: ["task", id],
    queryFn: () => api.task(id),
    retry: false,
  });

  if (query.isPending) {
    return (
      <div className="mx-auto w-full max-w-4xl p-6">
        <Skeleton />
      </div>
    );
  }
  if (query.isError) {
    return (
      <div className="mx-auto w-full max-w-4xl p-6">
        <ErrorNotice
          message={query.error.message}
          retry={() => void query.refetch()}
        />
      </div>
    );
  }

  const task = query.data;
  const currentStage = activeStageKey(task);
  const isChatRoute = /\/chat\/?$/.test(location.pathname);

  const stages = [
    { key: "chat", num: "01", label: "对话", Icon: MessageSquare },
    { key: "research", num: "02", label: "研究", Icon: BookOpen },
    { key: "execution", num: "03", label: "执行", Icon: Terminal },
    { key: "report", num: "04", label: "报告", Icon: FileCheck2 },
  ] as const;

  const showTopWaitingBanner =
    Boolean(task.waiting_reason) &&
    !(isChatRoute && task.waiting_reason === "confirm_goal");

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
      {/* Compact Unified Single-Bar Task Header with 4-Stage Segmented Control */}
      <header className="shrink-0 border-b border-[#1A202D] bg-[#0B0E15]/95 px-3 py-2 backdrop-blur sm:px-4">
        <div className="flex flex-wrap items-center justify-between gap-2.5">
          {/* Left: Sidebar Toggle + Task Title + Status */}
          <div className="flex min-w-0 items-center gap-2">
            {!sidebarOpen && (
              <button
                type="button"
                onClick={toggleSidebar}
                aria-label="展开侧边栏"
                title="展开侧边栏"
                className="hidden h-7 w-7 shrink-0 items-center justify-center rounded-lg text-[#8B94A8] transition-colors hover:bg-[#171D2B] hover:text-[#F3F4F6] md:inline-flex"
              >
                <PanelLeftOpen className="h-4 w-4" aria-hidden="true" />
              </button>
            )}
            <h1
              title={task.title}
              className="max-w-[180px] truncate text-[13.5px] font-semibold tracking-[-0.01em] text-[#F3F4F6] sm:max-w-[260px] lg:max-w-[320px]"
            >
              {task.title}
            </h1>
            <StatusBadge status={task.status} />
          </div>

          {/* Center: Compact 4-Stage Segmented Switcher */}
          <nav
            aria-label="任务阶段"
            className="order-3 flex w-full items-center justify-center overflow-x-auto sm:order-none sm:w-auto"
          >
            <div className="inline-flex items-center rounded-lg border border-[#1E2535] bg-[#10141E] p-0.5">
              {stages.map(({ key, num, label, Icon }) => {
                const isCurrentStage = currentStage === key;
                return (
                  <NavLink
                    key={key}
                    to={`/tasks/${encodeURIComponent(id)}/${key}`}
                    className={({ isActive }) =>
                      `inline-flex items-center gap-1.5 whitespace-nowrap rounded-md px-2.5 py-1 text-xs font-medium transition-colors ${
                        isActive
                          ? "bg-[#1D2436] text-[#F3F4F6] shadow-[inset_0_1px_0_rgba(255,255,255,0.06)]"
                          : "text-[#8B94A8] hover:text-[#E5E7EB]"
                      }`
                    }
                  >
                    <span className="hidden font-mono text-[10px] text-[#667085] xl:inline">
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
            </div>
          </nav>

          {/* Right: Demo Advance + Goal Artifact Drawer Toggle */}
          <div className="flex shrink-0 items-center gap-2">
            <DemoFlowAdvanceButton key={`demo:${id}`} task={task} />
            {isChatRoute && (
              <button
                type="button"
                onClick={toggleGoalPanel}
                aria-pressed={goalPanelOpen}
                title={goalPanelOpen ? "收起目标卡片" : "展开目标卡片"}
                className={`inline-flex h-8 items-center gap-1.5 rounded-lg border px-2.5 text-xs font-medium transition-colors ${
                  goalPanelOpen
                    ? "border-indigo-400/35 bg-indigo-500/12 text-indigo-200"
                    : "border-[#232B3D] bg-[#121622] text-[#9CA3B4] hover:border-[#323D56] hover:text-[#F3F4F6]"
                }`}
              >
                <PanelRight className="h-3.5 w-3.5" aria-hidden="true" />
                <span className="hidden sm:inline">目标卡片</span>
                {task.waiting_reason === "confirm_goal" && (
                  <span className="h-1.5 w-1.5 rounded-full bg-amber-400" />
                )}
              </button>
            )}
          </div>
        </div>
      </header>

      {/* Slim HITL Notice for Non-Chat Waiting Reasons */}
      {showTopWaitingBanner && task.waiting_reason && (
        <div className="shrink-0 border-b border-amber-500/20 bg-amber-500/8 px-4 py-2 text-xs text-amber-200">
          <div className="mx-auto flex max-w-[1440px] items-center gap-2">
            <ShieldAlert
              className="h-3.5 w-3.5 shrink-0 text-amber-400"
              aria-hidden="true"
            />
            <strong className="font-semibold text-amber-300">
              {waitingReasonLabels[task.waiting_reason]}
            </strong>
            <span className="text-amber-200/80">
              请核对下方信息后确认继续。{isMock && "（Mock 演示态）"}
            </span>
          </div>
        </div>
      )}

      {/* Stage Workspace Container */}
      {isChatRoute ? (
        <div className="flex min-h-0 flex-1 flex-col overflow-hidden">
          <Outlet key={`stage:${id}`} context={task} />
        </div>
      ) : (
        <div className="min-h-0 flex-1 overflow-y-auto">
          <div className="mx-auto w-full max-w-[1440px] px-4 py-5 sm:px-6 lg:px-8">
            <Outlet key={`stage:${id}`} context={task} />
          </div>
        </div>
      )}
    </div>
  );
}

function Chat() {
  const task = useOutletContext<Schema["TaskDetail"]>();
  return <GoalConversation key={task.id} taskId={task.id} />;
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
            manualCreateOpen={manualCreateOpen}
            onCloseManualCreate={() => setManualCreateOpen(false)}
          />
        }
      >
        <Route index element={<HomeChat key={chatSessionKey} />} />
        <Route
          path="tasks"
          element={
            <PageScrollContainer>
              <Dashboard
                onOpenManualCreate={() => setManualCreateOpen(true)}
                onStartNewChat={resetChat}
              />
            </PageScrollContainer>
          }
        />
        <Route path="tasks/:id" element={<TaskLayout />}>
          <Route index element={<Navigate to="chat" replace />} />
          <Route path="chat" element={<Chat />} />
          <Route path="research" element={isMock ? <Research /> : <ContractPending />} />
          <Route path="execution" element={isMock ? <Execution /> : <ContractPending />} />
          <Route path="report" element={isMock ? <Report /> : <ContractPending />} />
        </Route>
        <Route
          path="settings"
          element={
            <PageScrollContainer>
              <Settings />
            </PageScrollContainer>
          }
        />
        <Route
          path="*"
          element={
            <PageScrollContainer>
              <EmptyState title="页面不存在">
                <Link
                  to="/"
                  className="text-indigo-400 underline-offset-4 hover:underline"
                >
                  返回首页对话
                </Link>
              </EmptyState>
            </PageScrollContainer>
          }
        />
      </Route>
    </Routes>
  );
}
