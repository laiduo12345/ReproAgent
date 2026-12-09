import { useEffect, useRef, useState } from "react";
import { useMutation, useQueryClient } from "@tanstack/react-query";
import {
  ArrowRight,
  ArrowUp,
  Bot,
  CheckCircle2,
  ChevronDown,
  ChevronRight,
  Cpu,
  FileCode2,
  FileSpreadsheet,
  FlaskConical,
  Link2,
  Paperclip,
  RotateCcw,
  ShieldCheck,
  Sparkles,
  Target,
  Terminal,
  User,
  Wrench,
  X,
} from "lucide-react";
import { Link, useNavigate } from "react-router-dom";
import { api, isMock } from "./api/client";
import { goalReference, type Schema } from "./api/contracts";
import { Button, ErrorNotice, FactLevelTag, StatusBadge, VersionTag } from "./components";

export interface RegisteredTool {
  name: string;
  namespace: "orchestrator" | "research-mcp" | "execution-mcp";
  summary: string;
  policy: "只读" | "写草稿" | "人工门禁";
}

export const registeredGatewayTools: RegisteredTool[] = [
  {
    name: "orchestrator.create_task",
    namespace: "orchestrator",
    summary: "从对话上下文创建任务草稿并分配 task_id",
    policy: "写草稿",
  },
  {
    name: "orchestrator.update_goal_card",
    namespace: "orchestrator",
    summary: "自动填充问题现象、验收标准、环境与事实等级",
    policy: "写草稿",
  },
  {
    name: "research_mcp.search_docs",
    namespace: "research-mcp",
    summary: "检索官方文档、Issue 讨论与依赖兼容矩阵",
    policy: "只读",
  },
  {
    name: "orchestrator.freeze_goal",
    namespace: "orchestrator",
    summary: "固化不可变 GoalCardVersion（门禁 1）",
    policy: "人工门禁",
  },
  {
    name: "orchestrator.build_package",
    namespace: "orchestrator",
    summary: "整理候选修复方案与独立 Verification Oracle",
    policy: "写草稿",
  },
  {
    name: "orchestrator.dispatch_execution",
    namespace: "execution-mcp",
    summary: "冻结方案包并派发给 Execution Agent 隔离执行（门禁 2）",
    policy: "人工门禁",
  },
];

interface ToolCallItem {
  id: string;
  tool: string;
  status: "done" | "gated";
  durationMs: number;
  summary: string;
  argsPreview: string;
}

interface ChatTurn {
  id: string;
  role: "user" | "agent";
  content: string;
  attachment?: string;
  toolCalls?: ToolCallItem[];
  quickReplies?: string[];
  handoffTaskId?: string;
}

interface LiveTaskDraft {
  id: string;
  title: string;
  stage: "drafting" | "goal_frozen" | "dispatched";
  goalVersion: number;
  reviewedGoal: Schema["VersionRef"];
  revision: number;
  goalFrozen: boolean;
  symptom: string;
  expected: string[];
  envTags: string[];
  envConfirmed: boolean;
  planTitle?: string;
  planSnippet?: string;
  oracleChecks?: string[];
  reviewedPlan?: Schema["PlanDraft"];
  packageVersion?: number;
}

const starterPrompts = [
  {
    label: "pandas CSV 含空值转 int 报错",
    tag: "数据处理",
    prompt:
      "我用 pandas 读取 sample.csv 时，id 列因为有空值变成了 float64，强制 astype(int) 报 ValueError: cannot convert float NaN to integer，帮我复现并给出保留空值的修复方案。",
    attachment: "sample.csv",
  },
  {
    label: "NumPy 2.x 与旧版 OpenCV 冲突",
    tag: "依赖冲突",
    prompt:
      "升级到 numpy 2.1 后导入 cv2 报 _ARRAY_API not found，帮我定位兼容版本组合并在隔离容器里验证最小依赖约束。",
  },
  {
    label: "粘贴 GitHub Issue 链接自动复现",
    tag: "外部线索",
    prompt:
      "帮我分析这个 Issue 里的报错并在沙箱中复现验证：https://github.com/pandas-dev/pandas/issues/example-int64-na",
  },
  {
    label: "配置文件加载顺序导致启动异常",
    tag: "配置排错",
    prompt:
      "本地 .env 和 config.yaml 同时存在时，服务启动读取了错误的默认端口，帮我写最小复现并验证加载优先级修复。",
  },
];

function ToolCallCard({ item }: { item: ToolCallItem }) {
  const [open, setOpen] = useState(false);
  return (
    <div className="overflow-hidden rounded-lg border border-[#22293A] bg-[#0D1119] text-xs">
      <button
        type="button"
        onClick={() => setOpen((v) => !v)}
        className="flex w-full items-center justify-between gap-2 px-3 py-2 text-left transition-colors hover:bg-[#141A26]"
      >
        <div className="flex min-w-0 items-center gap-2">
          {open ? (
            <ChevronDown className="h-3.5 w-3.5 shrink-0 text-[#7C859B]" />
          ) : (
            <ChevronRight className="h-3.5 w-3.5 shrink-0 text-[#7C859B]" />
          )}
          <Wrench className="h-3 w-3 shrink-0 text-indigo-400" aria-hidden="true" />
          <span className="truncate font-mono text-[11px] font-medium text-indigo-200">
            {item.tool}
          </span>
          <span className="hidden truncate text-[11px] text-[#8B94A8] sm:inline">
            · {item.summary}
          </span>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <span className="font-mono text-[10px] text-[#6E778D] tabular-nums">
            {item.durationMs}ms
          </span>
          <span
            className={`inline-flex items-center gap-1 rounded-full border px-1.5 py-0.5 text-[10px] font-medium ${
              item.status === "done"
                ? "border-emerald-500/25 bg-emerald-500/10 text-emerald-300"
                : "border-amber-500/30 bg-amber-500/10 text-amber-300"
            }`}
          >
            <CheckCircle2 className="h-2.5 w-2.5" aria-hidden="true" />
            {item.status === "done" ? "Policy OK" : "待确认门禁"}
          </span>
        </div>
      </button>
      {open && (
        <pre className="overflow-x-auto border-t border-[#1B2230] bg-[#080B11] px-3 py-2 font-mono text-[11px] leading-relaxed text-[#A7B2C8]">
          {item.argsPreview}
        </pre>
      )}
    </div>
  );
}

const goalConfirmation = "确认目标卡片内容，请冻结目标并检索候选方案。";
const planConfirmation = "确认方案包与沙箱安全边界，立即移交给 Execution Agent 执行。";
const goalReplies = [
  "确认：Python 3.11 + pandas 2.2.3，缺失值保留为 <NA>，请开始研究方案",
  "直接按默认环境冻结目标并搜索候选修复",
];
const planReply = "确认方案包，移交给 Execution Agent 开始沙箱实验";

function deriveTitle(text: string): string {
  const normalized = text.toLowerCase();
  if (normalized.includes("numpy") || normalized.includes("cv2")) {
    return "NumPy 2.x 与 OpenCV ABI 兼容冲突复现";
  }
  if (normalized.includes("config") || text.includes("配置") || normalized.includes(".env")) {
    return "配置加载优先级与启动端口异常排查";
  }
  if (normalized.includes("github.com")) return "GitHub Issue 线索复现与最小补丁验证";
  return "pandas CSV 含空值列 Int64 类型转换修复";
}

export function HomeChat({
  onResetSession,
  onOpenManualCreate,
}: {
  onResetSession: () => void;
  onOpenManualCreate: () => void;
}) {
  const [input, setInput] = useState("");
  const [messages, setMessages] = useState<ChatTurn[]>([]);
  const [draft, setDraft] = useState<LiveTaskDraft | null>(null);
  const [toolsOpen, setToolsOpen] = useState(false);
  const [attachedSample, setAttachedSample] = useState<string | null>(null);
  const [realModeNotice, setRealModeNotice] = useState(false);
  const bottomRef = useRef<HTMLDivElement>(null);
  const taskId = useRef<string | null>(null);
  const client = useQueryClient();

  useEffect(() => {
    bottomRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages.length]);

  async function applyPrompt(trimmed: string, usedAttachment?: string) {
    const userMsg: ChatTurn = {
      id: `u-${Date.now()}`,
      role: "user",
      content: trimmed,
      attachment: usedAttachment,
    };

    // The transcript depicts the Agent. Task state is stored through the mock API.
    if (!draft) {
      let task = taskId.current ? await api.task(taskId.current)
        : await api.createTask({ prompt: `${deriveTitle(trimmed)}\n${trimmed}` });
      taskId.current = task.id;
      if (task.status === "CREATED") {
        task = await api.advanceDemo(task.id, "prepare_goal", task.revision);
      }
      const goal = await api.goal(task.id);
      const { id, title } = task;
      const nextDraft: LiveTaskDraft = {
        id,
        title,
        stage: "drafting",
        goalVersion: goal.version,
        reviewedGoal: goalReference(goal),
        revision: task.revision,
        goalFrozen: false,
        symptom: goal.observed_behavior.value ?? trimmed,
        expected: goal.acceptance_criteria.flatMap((fact) => fact.value ? [fact.value] : []),
        envTags: goal.environment.flatMap((fact) => fact.value ? [fact.value] : []),
        envConfirmed: false,
      };
      const agentMsg: ChatTurn = {
        id: `a-${Date.now() + 1}`,
        role: "agent",
        content:
          "演示任务已创建。右侧目标卡片使用 pandas 样例，请审阅复现环境和预期行为后确认。",
        toolCalls: [
          {
            id: "tc-1",
            tool: "orchestrator.create_task",
            status: "done",
            durationMs: 42,
            summary: `创建草稿 ${id}`,
            argsPreview: JSON.stringify(
              { title, source: "research_chat", budget_profile: "default" },
              null,
              2,
            ),
          },
          {
            id: "tc-2",
            tool: "orchestrator.update_goal_card",
            status: "done",
            durationMs: 68,
            summary: `写入事实分级与 ${goal.acceptance_criteria.length} 项验收标准`,
            argsPreview: JSON.stringify(
              {
                task_id: id,
                facts: [
                  { field: "symptom", level: "confirmed" },
                  { field: "runtime", level: "inferred" },
                ],
              },
              null,
              2,
            ),
          },
        ],
        quickReplies: goalReplies,
      };
      setMessages([userMsg, agentMsg]);
      setDraft(nextDraft);
      return;
    }

    // Stage 1 -> Stage 2: Freeze Goal Card, run research_mcp, generate candidate plan + Oracle
    if (draft.stage === "drafting" && (trimmed === goalConfirmation || goalReplies.includes(trimmed))) {
      let task = await api.task(draft.id);
      if (!task.goal_version) {
        const result = await api.confirmGoal(draft.id, {
          reviewed: draft.reviewedGoal, expected_revision: draft.revision,
        });
        task = result.task;
      }
      if (task.status === "RESEARCHING") {
        task = await api.advanceDemo(draft.id, "prepare_plan", task.revision);
      }
      const plan = await api.plan(task.id);
      const nextDraft: LiveTaskDraft = {
        ...draft,
        stage: "goal_frozen",
        goalVersion: plan.goal_version.version,
        goalFrozen: true,
        envTags: plan.environment_spec.dependencies,
        envConfirmed: true,
        planTitle: plan.candidates[0]?.title,
        planSnippet: plan.candidates[0]?.steps.join("\n"),
        oracleChecks: plan.verification_oracle.acceptance_assertions,
        reviewedPlan: plan,
        revision: task.revision,
      };
      const agentMsg: ChatTurn = {
        id: `a-${Date.now() + 1}`,
        role: "agent",
        content:
          `目标卡片已冻结为 v${plan.goal_version.version}。右侧显示候选方案、独立验证判据和执行边界，确认后即可开始 Mock 实验。`,
        toolCalls: [
          {
            id: "tc-3",
            tool: "orchestrator.freeze_goal",
            status: "done",
            durationMs: 31,
            summary: `固化 GoalCardVersion v${plan.goal_version.version}`,
            argsPreview: JSON.stringify(
              {
                task_id: draft.id,
                ...plan.goal_version,
              },
              null,
              2,
            ),
          },
          {
            id: "tc-4",
            tool: "research_mcp.search_docs",
            status: "done",
            durationMs: 318,
            summary: `载入 ${plan.source_evidence.length} 条样例文档证据`,
            argsPreview: JSON.stringify(
              { query: "pandas read_csv nullable Int64 NA", top_k: 2 },
              null,
              2,
            ),
          },
          {
            id: "tc-5",
            tool: "orchestrator.build_package",
            status: "gated",
            durationMs: 54,
            summary: `生成方案草稿 v${plan.reference.version} 与 Oracle`,
            argsPreview: JSON.stringify(
              {
                task_id: draft.id,
                network_policy: "offline",
                write_scope: "/workspace",
                oracle_assertions: plan.verification_oracle.acceptance_assertions.length,
              },
              null,
              2,
            ),
          },
        ],
        quickReplies: [planReply],
      };
      setMessages((prev) => [...prev, userMsg, agentMsg]);
      setDraft(nextDraft);
      return;
    }

    // Stage 2 -> Stage 3: Dispatch to Execution Agent!
    if (draft.stage === "goal_frozen" && draft.reviewedPlan && (trimmed === planConfirmation || trimmed === planReply)) {
      const plan = draft.reviewedPlan;
      const candidate = plan.candidates[0];
      if (!candidate) throw new Error("当前方案草稿没有可确认的候选方案");
      const current = await api.task(draft.id);
      const task = current.package_version ? current : (await api.confirmPlan(draft.id, {
        reviewed: plan.reference,
        expected_revision: draft.revision,
        selected_candidate_ids: [candidate.candidate_id],
      })).task;
      const nextDraft: LiveTaskDraft = {
        ...draft,
        stage: "dispatched",
        packageVersion: task.package_version?.version,
      };
      const agentMsg: ChatTurn = {
        id: `a-${Date.now() + 1}`,
        role: "agent",
        content:
          "方案包已冻结。进入执行监控台可以查看演示进度、实时日志、代码 Diff 和验证报告。",
        toolCalls: [
          {
            id: "tc-6",
            tool: "orchestrator.dispatch_execution",
            status: "done",
            durationMs: 85,
            summary: `移交 Execution Agent · ${task.latest_run_id}`,
            argsPreview: JSON.stringify(
              {
                task_id: draft.id,
                package_version: task.package_version,
                run_id: task.latest_run_id,
                sandbox_profile: "python3.11-cpu-offline",
                worker_queue: "local-default",
              },
              null,
              2,
            ),
          },
        ],
        handoffTaskId: draft.id,
      };
      setMessages((prev) => [...prev, userMsg, agentMsg]);
      setDraft(nextDraft);
      return;
    }

    await api.addMessage(draft.id, { text: trimmed });
    const awaitingGoal = draft.stage === "drafting";
    const followUp: ChatTurn = {
      id: `a-${Date.now() + 1}`,
      role: "agent",
      content: draft.stage === "dispatched" ? "补充信息已记录，可继续查看演示运行。"
        : awaitingGoal ? "补充信息已记录，请审阅右侧目标卡片并确认。"
          : "补充信息已记录，请审阅右侧方案并确认执行边界。",
      quickReplies: draft.stage === "dispatched" ? undefined : awaitingGoal ? goalReplies : [planReply],
      handoffTaskId: draft.stage === "dispatched" ? draft.id : undefined,
    };
    setMessages((prev) => [...prev, userMsg, followUp]);
  }

  const submit = useMutation({
    mutationFn: ({ text, attachment }: { text: string; attachment?: string }) =>
      applyPrompt(text, attachment),
    onSuccess: () => {
      setInput("");
      setAttachedSample(null);
    },
    onSettled: () => {
      void client.invalidateQueries({ queryKey: ["tasks"] });
      void client.invalidateQueries({ queryKey: ["dashboard"] });
      if (taskId.current) {
        void client.invalidateQueries({ queryKey: ["task", taskId.current] });
        void client.invalidateQueries({ queryKey: ["messages", taskId.current] });
        void client.invalidateQueries({ queryKey: ["events", taskId.current] });
        void client.invalidateQueries({ queryKey: ["progress", taskId.current] });
        void client.invalidateQueries({ queryKey: ["plan", taskId.current] });
      }
    },
  });
  const sendPrompt = (text: string, attachment?: string) => {
    if (!text.trim() || submit.isPending) return;
    if (!isMock) {
      setRealModeNotice(true);
      return;
    }
    submit.mutate({ text: text.trim(), attachment: attachment ?? attachedSample ?? undefined });
  };

  const hasConversation = messages.length > 0;

  const composerBox = (
    <div className="relative">
      {/* Tool Gateway Popover */}
      {toolsOpen && (
        <div className="mb-2.5 overflow-hidden rounded-xl border border-[#2A3348] bg-[#11151E] shadow-[0_12px_32px_rgba(0,0,0,0.55)]">
          <div className="flex items-center justify-between border-b border-[#1D2434] bg-[#0D1018] px-3.5 py-2.5">
            <div className="flex items-center gap-2">
              <Wrench className="h-3.5 w-3.5 text-indigo-400" aria-hidden="true" />
              <span className="text-xs font-semibold text-[#F3F4F6]">
                Tool Gateway 已注册平台工具
              </span>
              <span className="rounded bg-indigo-500/15 px-1.5 py-0.5 font-mono text-[10px] text-indigo-300">
                PolicyGuard 受控
              </span>
            </div>
            <button
              type="button"
              onClick={() => setToolsOpen(false)}
              aria-label="关闭工具列表"
              className="rounded p-1 text-[#7C859B] hover:bg-[#1A2030] hover:text-[#F3F4F6]"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
          <div className="grid grid-cols-1 gap-1.5 p-2.5 lg:grid-cols-2">
            {registeredGatewayTools.map((tool) => (
              <div
                key={tool.name}
                className="rounded-lg border border-[#1E2535] bg-[#151A26] px-3 py-2"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="font-mono text-[11px] font-medium text-indigo-200">
                    {tool.name}
                  </span>
                  <span
                    className={`shrink-0 rounded px-1.5 py-0.5 text-[10px] font-medium ${
                      tool.policy === "人工门禁"
                        ? "bg-amber-500/12 text-amber-300"
                        : tool.policy === "只读"
                          ? "bg-emerald-500/12 text-emerald-300"
                          : "bg-slate-400/12 text-slate-300"
                    }`}
                  >
                    {tool.policy}
                  </span>
                </div>
                <p className="mt-1 text-[11px] leading-snug text-[#8B94A8]">
                  {tool.summary}
                </p>
              </div>
            ))}
          </div>
        </div>
      )}

      <div className="rounded-2xl border border-[#283146] bg-[#121622] p-3 shadow-[0_8px_28px_rgba(0,0,0,0.35)] transition-colors focus-within:border-indigo-400/60">
        {attachedSample && (
          <div className="mb-2 flex items-center gap-2">
            <span className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-400/30 bg-indigo-500/12 px-2.5 py-1 text-xs text-indigo-200">
              <FileSpreadsheet className="h-3.5 w-3.5 text-emerald-400" />
              <span className="font-mono text-[11px]">{attachedSample}</span>
              <button
                type="button"
                aria-label="移除附件"
                onClick={() => setAttachedSample(null)}
                className="ml-1 text-indigo-300 hover:text-white"
              >
                <X className="h-3 w-3" />
              </button>
            </span>
          </div>
        )}

        <textarea
          rows={hasConversation ? 2 : 3}
          aria-label="Research Agent 对话输入"
          value={input}
          disabled={submit.isPending}
          onChange={(e) => setInput(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "Enter" && !e.shiftKey) {
              e.preventDefault();
              sendPrompt(input);
            }
          }}
          placeholder={
            hasConversation
              ? "继续和 Research Agent 对话、确认目标或补充条件（Enter 发送，Shift+Enter 换行）…"
              : "描述遇到的报错、粘贴 Traceback 或 GitHub Issue 链接，Research Agent 将自动创建并推进任务…"
          }
          className="w-full resize-none bg-transparent px-1 text-[14px] leading-relaxed text-[#F3F4F6] placeholder:text-[#6E778D] focus:outline-none"
        />

        <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2 border-t border-[#1D2434] pt-2.5">
          <div className="flex flex-wrap items-center gap-1.5">
            <button
              type="button"
              onClick={() =>
                setAttachedSample((cur) => (cur ? null : "sample.csv"))
              }
              disabled={!isMock}
              title={isMock ? "附加示例文件（Mock 演示）" : "文件上传将在 M1 接入"}
              className="inline-flex h-7 items-center gap-1.5 rounded-lg border border-[#252D40] bg-[#171C29] px-2.5 text-[11px] font-medium text-[#A1A9BC] transition-colors hover:border-[#34405B] hover:text-[#F3F4F6] disabled:opacity-50"
            >
              <Paperclip className="h-3.5 w-3.5" aria-hidden="true" />
              <span>附加样本</span>
            </button>

            <button
              type="button"
              onClick={() => setToolsOpen((v) => !v)}
              className={`inline-flex h-7 items-center gap-1.5 rounded-lg border px-2.5 text-[11px] font-medium transition-colors ${
                toolsOpen
                  ? "border-indigo-400/50 bg-indigo-500/18 text-indigo-200"
                  : "border-[#252D40] bg-[#171C29] text-[#A1A9BC] hover:border-indigo-400/35 hover:text-[#F3F4F6]"
              }`}
            >
              <Wrench className="h-3 w-3 text-indigo-400" aria-hidden="true" />
              <span>Tool Gateway · {registeredGatewayTools.length}</span>
            </button>
          </div>

          <div className="flex items-center gap-2">
            <span className="hidden text-[11px] text-[#6E778D] sm:inline">
              Research Agent
            </span>
            <button
              type="button"
              disabled={!input.trim() || submit.isPending}
              onClick={() => sendPrompt(input)}
              aria-label="发送消息"
              className="inline-flex h-8 w-8 items-center justify-center rounded-lg bg-[#4F46E5] text-white shadow-[0_1px_2px_rgba(0,0,0,0.4)] transition-colors hover:bg-[#4338CA] disabled:bg-[#1E2334] disabled:text-[#5B6478]"
            >
              <ArrowUp className="h-4 w-4" aria-hidden="true" />
            </button>
          </div>
        </div>
      </div>
      {submit.isError && <ErrorNotice message={submit.error.message} />}
    </div>
  );

  // Empty State: Modern Agent-First Landing Chat (Claude / Devin / ChatGPT style)
  if (!hasConversation) {
    return (
      <div className="mx-auto flex min-h-[calc(100vh-4rem)] max-w-3xl flex-col justify-center py-8">
        <div className="mb-8 text-center">
          <div className="mb-4 inline-flex items-center gap-2 rounded-full border border-indigo-400/25 bg-indigo-500/10 px-3 py-1 text-[11px] font-medium text-indigo-300">
            <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
            <span>Research Agent · 通过 Tool Gateway 自动编排复现与验证</span>
          </div>
          <h1 className="text-3xl font-semibold tracking-[-0.03em] text-[#F3F4F6] sm:text-4xl">
            今天要排查什么故障？
          </h1>
          <p className="mx-auto mt-2.5 max-w-xl text-[13.5px] leading-relaxed text-[#8B94A8]">
            直接告诉我报错现象、粘贴堆栈或 Issue 链接。我会通过平台工具自动整理目标卡片、检索方案并在确认后交给{" "}
            <span className="font-mono text-xs text-indigo-300">
              Execution Agent
            </span>{" "}
            隔离验证。
          </p>
        </div>

        {composerBox}

        {realModeNotice && (
          <div
            role="status"
            className="mt-3 rounded-xl border border-amber-500/30 bg-amber-500/10 px-4 py-2.5 text-xs text-amber-200"
          >
            当前为真实 API 模式，对话建单与 Tool Gateway 接口将在 M1 接入。运行{" "}
            <code className="rounded bg-black/30 px-1.5 py-0.5 font-mono text-[11px] text-amber-100">
              npm run dev:mock
            </code>{" "}
            可体验完整的 Mock 对话编排流程。
          </div>
        )}

        {/* Quick-Start Scenarios */}
        <div className="mt-6">
          <p className="mb-2.5 text-center text-[11px] font-medium tracking-wide text-[#6E778D]">
            或者选择一个场景立即体验对话式建单与工具调用
          </p>
          <div className="grid grid-cols-1 gap-2.5 sm:grid-cols-2">
            {starterPrompts.map((item) => (
              <button
                key={item.label}
                type="button"
                onClick={() => sendPrompt(item.prompt, item.attachment)}
                className="group flex items-start justify-between gap-3 rounded-xl border border-[#1E2433] bg-[#10141D]/90 p-3.5 text-left transition-all hover:border-indigo-400/40 hover:bg-[#151A27]"
              >
                <div className="min-w-0">
                  <span className="inline-block rounded bg-[#1A2030] px-1.5 py-0.5 font-mono text-[10px] text-indigo-300">
                    {item.tag}
                  </span>
                  <p className="mt-1.5 text-[13px] font-medium text-[#E5E7EB] group-hover:text-white">
                    {item.label}
                  </p>
                </div>
                <ArrowRight
                  className="mt-1 h-4 w-4 shrink-0 text-[#5B6478] transition-transform group-hover:translate-x-0.5 group-hover:text-indigo-300"
                  aria-hidden="true"
                />
              </button>
            ))}
          </div>
        </div>

        {/* Fallback Traditional Orchestrator Entry */}
        <div className="mt-7 flex flex-wrap items-center justify-center gap-4 text-xs text-[#7C859B]">
          <button
            type="button"
            onClick={onOpenManualCreate}
            className="inline-flex items-center gap-1.5 rounded-lg border border-[#22293A] bg-[#11151E] px-3 py-1.5 text-xs text-[#A1A9BC] transition-colors hover:border-[#34405B] hover:text-[#F3F4F6]"
          >
            <FileCode2 className="h-3.5 w-3.5 text-[#7C859B]" aria-hidden="true" />
            传统方式：通过 Task Orchestrator 表单新建
          </button>
          <Link
            to="/tasks"
            className="inline-flex items-center gap-1 text-indigo-400 transition-colors hover:text-indigo-300"
          >
            浏览全部任务总览
            <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
          </Link>
        </div>
      </div>
    );
  }

  // Active Conversation: Split Canvas (Left = Agent Chat + Tool Traces, Right = Live Structured Task Artifact)
  return (
    <div className="flex flex-col gap-4 lg:h-[calc(100vh-3rem)]">
      {/* Compact Session Header */}
      <header className="flex flex-wrap items-center justify-between gap-3 border-b border-[#1C2230] pb-3">
        <div className="flex min-w-0 items-center gap-2.5">
          <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border border-indigo-400/30 bg-indigo-500/15 text-indigo-300">
            <FlaskConical className="h-3.5 w-3.5" aria-hidden="true" />
          </span>
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <h1 className="truncate text-[15px] font-semibold text-[#F3F4F6]">
                {draft?.title ?? "新排错对话"}
              </h1>
              <span className="rounded border border-[#252D40] bg-[#141925] px-1.5 py-0.5 font-mono text-[10px] text-[#9CA3B4]">
                {draft?.id}
              </span>
              <StatusBadge
                status={
                  draft?.stage === "dispatched"
                    ? "EXECUTING"
                    : draft?.stage === "goal_frozen"
                      ? "WAITING_USER"
                      : "CREATED"
                }
              />
            </div>
          </div>
        </div>

        <div className="flex items-center gap-2">
          <Button size="sm" variant="ghost" onClick={onOpenManualCreate}>
            传统表单新建
          </Button>
          <Button size="sm" variant="secondary" onClick={onResetSession}>
            <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
            开启新对话
          </Button>
        </div>
      </header>

      {/* Split Workspace */}
      <div className="grid min-h-0 flex-1 grid-cols-1 gap-5 lg:grid-cols-[1.25fr_0.9fr]">
        {/* Left: Scrollable Chat + Docked Composer */}
        <div className="flex min-h-0 flex-col">
          <div className="flex-1 space-y-5 overflow-y-auto pr-1 pb-4">
            {messages.map((msg) =>
              msg.role === "user" ? (
                <div key={msg.id} className="flex justify-end">
                  <div className="max-w-[85%] space-y-2 rounded-2xl rounded-tr-sm border border-indigo-400/25 bg-indigo-500/12 px-4 py-3">
                    <div className="flex items-center gap-1.5 text-[11px] text-indigo-200/80">
                      <User className="h-3 w-3" aria-hidden="true" />
                      <span>你</span>
                    </div>
                    <p className="text-[13.5px] leading-relaxed text-[#F3F4F6]">
                      {msg.content}
                    </p>
                    {msg.attachment && (
                      <div className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-400/25 bg-[#0F131F] px-2.5 py-1 text-xs text-[#D1D5DB]">
                        <FileSpreadsheet className="h-3.5 w-3.5 text-emerald-400" />
                        <span className="font-mono text-[11px]">
                          {msg.attachment}
                        </span>
                      </div>
                    )}
                  </div>
                </div>
              ) : (
                <div key={msg.id} className="flex items-start gap-3">
                  <span className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border border-indigo-400/30 bg-indigo-500/15 text-indigo-300">
                    <Bot className="h-4 w-4" aria-hidden="true" />
                  </span>
                  <div className="min-w-0 flex-1 space-y-2.5">
                    <div className="flex items-center gap-2 text-[11px] text-[#8B94A8]">
                      <span className="font-medium text-[#E5E7EB]">
                        Research Agent
                      </span>
                      <span>·</span>
                      <span className="font-mono text-[10px] text-indigo-300">
                        Tool Gateway
                      </span>
                    </div>

                    {msg.toolCalls && msg.toolCalls.length > 0 && (
                      <div className="space-y-1.5">
                        {msg.toolCalls.map((tc) => (
                          <ToolCallCard key={tc.id} item={tc} />
                        ))}
                      </div>
                    )}

                    <div className="rounded-xl border border-[#1E2535] bg-[#121620] px-4 py-3 text-[13.5px] leading-relaxed text-[#D8E0EE]">
                      {msg.content}
                    </div>

                    {msg.quickReplies && msg.quickReplies.length > 0 && (
                      <div className="flex flex-wrap gap-2 pt-0.5">
                        {msg.quickReplies.map((reply) => (
                          <button
                            key={reply}
                            type="button"
                            disabled={submit.isPending}
                            onClick={() => sendPrompt(reply)}
                            className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-400/35 bg-indigo-500/12 px-3 py-1.5 text-xs font-medium text-indigo-200 transition-colors hover:bg-indigo-500/22 hover:text-white"
                          >
                            <Sparkles className="h-3 w-3 shrink-0" />
                            <span>{reply}</span>
                          </button>
                        ))}
                      </div>
                    )}

                    {msg.handoffTaskId && (
                      <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-emerald-500/30 bg-emerald-500/8 px-4 py-3">
                        <div className="flex items-center gap-2.5 text-xs">
                          <Terminal className="h-4 w-4 shrink-0 text-emerald-400" />
                          <div>
                            <p className="font-semibold text-emerald-200">
                              已移交 Execution Agent 执行
                            </p>
                            <p className="text-[11px] text-emerald-200/75">
                              可在执行监控台观察实时日志、Diff 与独立验证结果
                            </p>
                          </div>
                        </div>
                        <Link
                          to={`/tasks/${msg.handoffTaskId}/execution`}
                          className="inline-flex items-center gap-1.5 rounded-lg bg-[#4F46E5] px-3 py-1.5 text-xs font-medium text-white transition-colors hover:bg-[#4338CA]"
                        >
                          打开执行监控台
                          <ArrowRight className="h-3.5 w-3.5" />
                        </Link>
                      </div>
                    )}
                  </div>
                </div>
              ),
            )}
            <div ref={bottomRef} />
          </div>

          <div className="pt-2">{composerBox}</div>
        </div>

        {/* Right: Live Auto-Populated Task Artifact Panel */}
        {draft && (
          <aside className="flex min-h-0 flex-col overflow-hidden rounded-xl border border-[#1F2533] bg-[#11151E]">
            <header className="flex items-center justify-between gap-2 border-b border-[#1C2230] px-4 py-3">
              <div className="flex items-center gap-2">
                <Target className="h-4 w-4 text-indigo-400" aria-hidden="true" />
                <div>
                  <h2 className="text-sm font-semibold text-[#F3F4F6]">
                    Agent 实时任务画布
                  </h2>
                  <p className="text-[11px] text-[#7C859B]">
                    由 Research Agent 自动填充，替代传统表单
                  </p>
                </div>
              </div>
              <VersionTag version={draft.goalVersion} frozen={draft.goalFrozen} />
            </header>

            <div className="flex-1 space-y-3.5 overflow-y-auto p-4">
              {/* Step 1: Goal Card */}
              <div className="rounded-xl border border-[#202737] bg-[#151A26] p-3.5">
                <div className="mb-2 flex items-center justify-between gap-2">
                  <span className="text-xs font-semibold text-[#E5E7EB]">
                    问题现象
                  </span>
                  <FactLevelTag level="confirmed" />
                </div>
                <p className="text-xs leading-relaxed text-[#CBD5E1]">
                  {draft.symptom}
                </p>
              </div>

              <div className="rounded-xl border border-[#202737] bg-[#151A26] p-3.5">
                <div className="mb-2 flex items-center justify-between gap-2">
                  <span className="text-xs font-semibold text-[#E5E7EB]">
                    验收标准
                  </span>
                  <FactLevelTag level="confirmed" />
                </div>
                <ul className="space-y-1.5 text-xs text-[#CBD5E1]">
                  {draft.expected.map((line) => (
                    <li key={line} className="flex items-start gap-2">
                      <CheckCircle2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-emerald-400" />
                      <span>{line}</span>
                    </li>
                  ))}
                </ul>
              </div>

              <div className="rounded-xl border border-[#202737] bg-[#151A26] p-3.5">
                <div className="mb-2 flex items-center justify-between gap-2">
                  <span className="text-xs font-semibold text-[#E5E7EB]">
                    运行环境
                  </span>
                  <FactLevelTag
                    level={draft.envConfirmed ? "confirmed" : "inferred"}
                  />
                </div>
                <div className="flex flex-wrap gap-1.5">
                  {draft.envTags.map((tag) => (
                    <span
                      key={tag}
                      className="rounded border border-[#2A3348] bg-[#0E121B] px-2 py-0.5 font-mono text-[11px] text-[#D4DCEB]"
                    >
                      {tag}
                    </span>
                  ))}
                </div>
              </div>

              {/* Step 2+: Candidate Plan & Verification Oracle */}
              {draft.planTitle && (
                <div className="rounded-xl border border-indigo-400/35 bg-indigo-500/8 p-3.5">
                  <div className="mb-2 flex items-center justify-between gap-2">
                    <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-indigo-200">
                      <ShieldCheck className="h-3.5 w-3.5 text-indigo-400" />
                      候选方案包 &amp; 冻结判据
                    </span>
                    <VersionTag
                      version={draft.packageVersion ?? draft.reviewedPlan?.reference.version ?? 1}
                      frozen={draft.stage === "dispatched"}
                      prefix="Pkg v"
                    />
                  </div>
                  <p className="text-xs font-medium text-[#F3F4F6]">
                    {draft.planTitle}
                  </p>
                  {draft.planSnippet && (
                    <pre className="mt-2 overflow-x-auto rounded-lg border border-[#1E2536] bg-[#0A0D14] px-2.5 py-2 font-mono text-[11px] text-indigo-200">
                      {draft.planSnippet}
                    </pre>
                  )}
                  {draft.oracleChecks && (
                    <ul className="mt-2.5 space-y-1 border-t border-indigo-400/20 pt-2.5 text-[11px] text-[#CBD5E1]">
                      {draft.oracleChecks.map((check) => (
                        <li key={check} className="flex items-center gap-1.5">
                          <CheckCircle2 className="h-3 w-3 shrink-0 text-emerald-400" />
                          <span className="font-mono">{check}</span>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>
              )}
            </div>

            {/* Sticky Contextual Action Footer */}
            <footer className="border-t border-[#1C2230] bg-[#0D1018] px-4 py-3">
              {draft.stage === "drafting" && (
                <Button
                  variant="primary"
                  className="w-full"
                  disabled={submit.isPending}
                  onClick={() => sendPrompt(goalConfirmation)}
                >
                  确认目标并开始研究
                  <ArrowRight className="h-4 w-4" />
                </Button>
              )}
              {draft.stage === "goal_frozen" && (
                <Button
                  variant="primary"
                  className="w-full"
                  disabled={submit.isPending}
                  onClick={() => sendPrompt(planConfirmation)}
                >
                  <Cpu className="h-4 w-4" />
                  确认并交给 Execution Agent
                </Button>
              )}
              {draft.stage === "dispatched" && (
                <div className="flex items-center gap-2">
                  <Link
                    to={`/tasks/${draft.id}/execution`}
                    className="inline-flex h-9 flex-1 items-center justify-center gap-2 rounded-lg bg-[#4F46E5] px-3 text-[13px] font-medium text-white transition-colors hover:bg-[#4338CA]"
                  >
                    <Terminal className="h-4 w-4" />
                    进入执行监控台
                  </Link>
                  <Link
                    to={`/tasks/${draft.id}/research`}
                    className="inline-flex h-9 items-center justify-center gap-1 rounded-lg border border-[#2C3448] bg-[#171C28] px-3 text-xs font-medium text-[#D1D5DB] hover:bg-[#1F2636]"
                  >
                    <Link2 className="h-3.5 w-3.5" />
                    方案详情
                  </Link>
                </div>
              )}
            </footer>
          </aside>
        )}
      </div>
    </div>
  );
}

export function ManualOrchestratorModal({
  open,
  onClose,
}: {
  open: boolean;
  onClose: () => void;
}) {
  const [title, setTitle] = useState("");
  const [symptom, setSymptom] = useState("");
  const [runtime, setRuntime] = useState("Python 3.11 / pandas 2.2.3");
  const [researchMode, setResearchMode] = useState("多方案自动探索");
  const [submitted, setSubmitted] = useState(false);
  const client = useQueryClient();
  const navigate = useNavigate();
  const create = useMutation({
    mutationFn: () => api.createTask({
      prompt: [
        title.trim(), symptom.trim(), runtime.trim() && `运行环境：${runtime.trim()}`,
        `研究模式：${researchMode}`,
      ].filter(Boolean).join("\n"),
    }),
    onSuccess: (task) => {
      void client.invalidateQueries({ queryKey: ["tasks"] });
      void client.invalidateQueries({ queryKey: ["dashboard"] });
      setTitle("");
      setSymptom("");
      onClose();
      navigate(`/tasks/${encodeURIComponent(task.id)}/chat`);
    },
  });

  useEffect(() => {
    if (!open) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/70 p-4 backdrop-blur-xs"
      role="dialog"
      aria-modal="true"
      aria-labelledby="manual-create-title"
      onClick={onClose}
    >
      <div
        className="w-full max-w-lg overflow-hidden rounded-2xl border border-[#283146] bg-[#11151E] shadow-[0_24px_60px_rgba(0,0,0,0.65)]"
        onClick={(e) => e.stopPropagation()}
      >
        <header className="flex items-center justify-between border-b border-[#1C2230] px-5 py-4">
          <div>
            <h2
              id="manual-create-title"
              className="text-base font-semibold text-[#F3F4F6]"
            >
              通过 Task Orchestrator 新建任务
            </h2>
            <p className="mt-0.5 text-xs text-[#8B94A8]">
              传统结构化建单入口；你也可以直接回到首页与 Research Agent 对话自动生成。
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="关闭弹窗"
            className="rounded-lg p-1.5 text-[#7C859B] hover:bg-[#1A2030] hover:text-[#F3F4F6]"
          >
            <X className="h-4 w-4" />
          </button>
        </header>

        <div className="space-y-4 p-5">
          {!isMock && submitted && (
            <div className="rounded-xl border border-indigo-400/35 bg-indigo-500/12 px-3.5 py-2.5 text-xs text-indigo-200">
              当前为真实 API 模式，任务创建接口将在 M1 接入。运行{" "}
              <code className="rounded bg-black/30 px-1 py-0.5 font-mono text-[11px]">
                npm run dev:mock
              </code>{" "}
              可浏览 Mock 演示流程。
            </div>
          )}
          {create.isError && <ErrorNotice message={create.error.message} />}

          <label className="block space-y-1.5 text-xs">
            <span className="font-medium text-[#CBD5E1]">任务标题</span>
            <input
              value={title}
              onChange={(e) => setTitle(e.target.value)}
              placeholder="例如：pandas CSV 含空值列转 Int64 失败"
              className="h-9 w-full rounded-lg border border-[#252D40] bg-[#151A26] px-3 text-xs text-[#F3F4F6] placeholder:text-[#687187] focus:border-indigo-400/60 focus:outline-none"
            />
          </label>

          <label className="block space-y-1.5 text-xs">
            <span className="font-medium text-[#CBD5E1]">问题现象 / 堆栈</span>
            <textarea
              rows={3}
              value={symptom}
              onChange={(e) => setSymptom(e.target.value)}
              placeholder="粘贴报错信息、期望行为或公开 Issue 链接…"
              className="w-full rounded-lg border border-[#252D40] bg-[#151A26] p-3 text-xs text-[#F3F4F6] placeholder:text-[#687187] focus:border-indigo-400/60 focus:outline-none"
            />
          </label>

          <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
            <label className="block space-y-1.5 text-xs">
              <span className="font-medium text-[#CBD5E1]">运行环境</span>
              <input
                value={runtime}
                onChange={(e) => setRuntime(e.target.value)}
                className="h-9 w-full rounded-lg border border-[#252D40] bg-[#151A26] px-3 font-mono text-xs text-[#E5E7EB] focus:border-indigo-400/60 focus:outline-none"
              />
            </label>
            <label className="block space-y-1.5 text-xs">
              <span className="font-medium text-[#CBD5E1]">研究模式</span>
              <select
                value={researchMode}
                onChange={(event) => setResearchMode(event.target.value)}
                className="h-9 w-full rounded-lg border border-[#252D40] bg-[#151A26] px-2.5 text-xs text-[#E5E7EB] focus:border-indigo-400/60 focus:outline-none"
              >
                <option>多方案自动探索</option>
                <option>指定方案验证</option>
              </select>
            </label>
          </div>
        </div>

        <footer className="flex items-center justify-end gap-2 border-t border-[#1C2230] bg-[#0E121A] px-5 py-3.5">
          <Button size="sm" variant="ghost" onClick={onClose}>
            取消
          </Button>
          <Button
            size="sm"
            variant="primary"
            disabled={isMock && (!title.trim() || create.isPending)}
            onClick={() => isMock ? create.mutate() : setSubmitted(true)}
          >
            {isMock ? "提交草稿（Mock）" : "提交草稿 · M1 接入"}
          </Button>
        </footer>
      </div>
    </div>
  );
}
