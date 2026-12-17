import { consentStatus, useTaskConsent } from "./OutboundConsent";
import { ModelPicker, useModelSelection } from "./ModelPicker";
import { ResearchActivity } from "./ResearchActivity";
import { lazy, Suspense, useEffect, useLayoutEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useLocation, useNavigate } from "react-router-dom";
import {
  ArrowRight,
  Bot,
  Check,
  Copy,
  ExternalLink,
  FileText,
  FlaskConical,
  Paperclip,
  PanelLeftOpen,
  Sparkles,
  Target,
  Upload,
} from "lucide-react";
import { api, ApiRequestError } from "./api/client";
import { goalReference, type Schema } from "./api/contracts";
import { ChatComposer, formatFileSize } from "./ChatComposer";
import { Dialog } from "./Dialog";
import { GoalArtifactPanel } from "./GoalArtifactPanel";
import { MarkdownMessage } from "./MarkdownMessage";
import { Button, ErrorNotice, Skeleton } from "./components";
import { useWorkspace } from "./store";

const GoalEditor = lazy(() => import("./GoalEditor"));

const confirmationPhrases = new Set([
  "确认目标",
  "确认目标卡片",
  "确认目标卡片内容",
  "确认目标并开始研究",
  "确认目标卡片内容，请冻结目标并检索候选方案",
  "confirm goal",
  "i confirm the goal",
  "yes, confirm the goal",
]);

const starterPrompts = [
  {
    tag: "数据处理",
    label: "pandas CSV 含空值列转 Int64 报错",
    prompt:
      "目标：修复 pandas 读取含空值 CSV 时 id 列类型转换异常\n实际：read_csv 将含空值的 id 列推断为 float64，astype(int) 报 ValueError: cannot convert float NaN to integer\n预期：保留缺失值为 <NA>，且 id 列类型为 pandas nullable Int64",
  },
  {
    tag: "依赖冲突",
    label: "NumPy 2.x 与旧版 OpenCV ABI 冲突",
    prompt:
      "目标：定位并修复 NumPy 2.1 与 opencv-python 的二进制兼容冲突\n实际：升级 numpy 2.1 后 import cv2 报 _ARRAY_API not found\n预期：在 Python 3.11 隔离容器中给出最小可运行依赖约束并通过导入检查",
  },
  {
    tag: "配置排错",
    label: ".env 与 config.yaml 加载顺序异常",
    prompt:
      "目标：排查服务启动时端口配置被默认值覆盖的问题\n实际：本地同时存在 .env 和 config.yaml 时，服务启动仍监听默认端口 8000\n预期：明确加载优先级并验证环境变量覆盖配置文件",
  },
  {
    tag: "编码异常",
    label: "Windows/Linux 跨平台 CSV 编码解码失败",
    prompt:
      "目标：复现并修复读取 UTF-8 BOM CSV 文件的字段名异常\n实际：读取带 BOM 的 CSV 后首列列名带有 \\ufeff 前缀导致 KeyError\n预期：统一使用 utf-8-sig 兼容读取，无 BOM 残留且回归测试通过",
  },
];

interface DraftCarryState {
  draftText?: string;
  draftUrl?: string;
  draftShowUrl?: boolean;
  draftError?: string;
}

interface PendingTurn {
  text?: string;
  filename?: string;
  fileSize?: number;
  url?: string;
}

function formatMessageTime(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return "";
  return date.toLocaleTimeString("zh-CN", {
    hour: "2-digit",
    minute: "2-digit",
  });
}

function CopyTextButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      type="button"
      onClick={() => {
        void navigator.clipboard?.writeText(text);
        setCopied(true);
        window.setTimeout(() => setCopied(false), 1500);
      }}
      title="复制消息"
      className="inline-flex h-6 items-center gap-1 rounded px-1.5 text-[11px] text-[#6E778D] opacity-0 transition-all hover:bg-[#171D2B] hover:text-[#E5E7EB] group-hover:opacity-100 focus-visible:opacity-100"
    >
      {copied ? (
        <Check className="h-3 w-3 text-emerald-400" aria-hidden="true" />
      ) : (
        <Copy className="h-3 w-3" aria-hidden="true" />
      )}
      <span>{copied ? "已复制" : "复制"}</span>
    </button>
  );
}

function MessageRow({ message }: { message: Schema["TaskMessage"] }) {
  const isUser = message.role === "user";

  if (isUser) {
    return (
      <div
        id={`message-${message.message_id}`}
        className="flex justify-end"
      >
        <article className="max-w-[85%] space-y-2 rounded-2xl rounded-br-sm border border-indigo-400/20 bg-[#182034] px-4 py-3 text-[14px] leading-relaxed text-[#F3F4F6] sm:max-w-[78%]">
          {message.source && (
            <div className="rounded-xl border border-[#2B3550] bg-[#101523] p-2.5 text-xs">
              <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-[#8B94A8]">
                <span className="rounded bg-indigo-500/15 px-1.5 py-0.5 font-mono text-[10px] uppercase text-indigo-300">
                  {message.source.platform}
                </span>
                <span>外部来源 · 仅作为待核实材料</span>
              </div>
              {message.source.title && (
                <p className="mt-1 font-medium text-[#E5E7EB]">
                  {message.source.title}
                </p>
              )}
              <a
                className="mt-1 inline-flex max-w-full items-center gap-1 break-all text-[11px] text-indigo-300 hover:underline"
                href={
                  /^https?:\/\//.test(message.source.url)
                    ? message.source.url
                    : undefined
                }
                target="_blank"
                rel="noreferrer"
              >
                <span className="truncate">{message.source.url}</span>
                <ExternalLink className="h-3 w-3 shrink-0" aria-hidden="true" />
              </a>
            </div>
          )}

          {message.text && (
            <p className="whitespace-pre-wrap break-words text-[14px] leading-relaxed text-[#F3F4F6]">
              {message.text}
            </p>
          )}

          {message.attachments.length > 0 && (
            <div className="flex flex-wrap gap-1.5 pt-0.5">
              {message.attachments.map((attachment) => (
                <div
                  key={attachment.artifact_id}
                  title={`SHA-256: ${attachment.sha256}`}
                  className="inline-flex max-w-full items-center gap-2 rounded-lg border border-indigo-400/25 bg-[#0F1422] px-2.5 py-1.5 text-xs text-[#D4DCEB]"
                >
                  <Paperclip
                    className="h-3.5 w-3.5 shrink-0 text-indigo-300"
                    aria-hidden="true"
                  />
                  <span className="truncate font-mono text-[11px]">
                    {attachment.filename ?? attachment.artifact_id}
                  </span>
                  <span className="shrink-0 text-[10px] text-[#8B94A8] tabular-nums">
                    {formatFileSize(attachment.size_bytes)}
                  </span>
                </div>
              ))}
            </div>
          )}
        </article>
      </div>
    );
  }

  return (
    <article
      id={`message-${message.message_id}`}
      className="group flex items-start gap-3.5"
    >
      <span className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border border-indigo-400/25 bg-indigo-500/12 text-indigo-300">
        <Bot className="h-4 w-4" aria-hidden="true" />
      </span>
      <div className="min-w-0 flex-1 space-y-1.5">
        <div className="flex items-center gap-2 text-xs">
          <span className="font-medium text-[#E5E7EB]">Research Agent</span>
          <time
            dateTime={message.created_at}
            className="font-mono text-[11px] text-[#6E778D] tabular-nums"
          >
            {formatMessageTime(message.created_at)}
          </time>
          <div className="ml-auto">
            <CopyTextButton text={message.text} />
          </div>
        </div>
        <MarkdownMessage text={message.text} />
      </div>
    </article>
  );
}

export function GoalConversation({ taskId }: { taskId?: string }) {
  const client = useQueryClient();
  const navigate = useNavigate();
  const location = useLocation();
  const carry = (location.state as DraftCarryState | null) ?? null;
  const { sidebarOpen, toggleSidebar, goalPanelOpen, setGoalPanelOpen } =
    useWorkspace();

  const selection = useModelSelection(taskId);
  const createdId = useRef(taskId);
  const active = useRef(false);
  useLayoutEffect(() => {
    active.current = true;
    return () => {
      active.current = false;
    };
  }, []);

  const [text, setText] = useState(carry?.draftText ?? "");
  const typedReview = useRef<Schema["ConfirmationRequest"] | undefined>(undefined);
  const [stagedFile, setStagedFile] = useState<File | null>(null);
  const [url, setUrl] = useState(carry?.draftUrl ?? "");
  const [showUrl, setShowUrl] = useState(Boolean(carry?.draftShowUrl));
  const [inputError, setInputError] = useState(carry?.draftError ?? "");
  const [editing, setEditing] = useState<{ card: Schema["GoalCardVersion"]; revision: number; locked: boolean }>();
  const [dragging, setDragging] = useState(false);
  const [pendingTurn, setPendingTurn] = useState<PendingTurn | null>(null);

  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const transcriptRef = useRef<HTMLDivElement>(null);

  const task = useQuery({
    queryKey: ["task", taskId],
    queryFn: () => api.task(taskId!),
    enabled: !!taskId,
    retry: false,
  });

  const messages = useQuery({
    queryKey: ["messages", taskId],
    queryFn: () => api.messages(taskId!),
    enabled: !!taskId,
    retry: false,
  });

  const goal = useQuery({
    queryKey: ["goal", taskId],
    enabled: !!taskId,
    retry: false,
    queryFn: async () => {
      try {
        return await api.goal(taskId!);
      } catch (error) {
        if (error instanceof ApiRequestError && error.status === 404) {
          return null;
        }
        throw error;
      }
    },
  });

  useEffect(() => {
    if (transcriptRef.current) {
      transcriptRef.current.scrollTop = transcriptRef.current.scrollHeight;
    }
  }, [messages.data?.length, pendingTurn]);

  async function refresh(id: string) {
    await Promise.all(
      ["task", "messages", "goal"].map((key) =>
        client.invalidateQueries({ queryKey: [key, id] }),
      ),
    );
    await client.invalidateQueries({ queryKey: ["tasks"] });
    await client.invalidateQueries({ queryKey: ["dashboard"] });
  }

  async function ensureTask(prompt?: string) {
    if (createdId.current) return { id: createdId.current, wasNew: false };
    const created = await api.createTask({
      ...(prompt && { prompt }),
      ...(Object.keys(selection.picks).length > 0 && { model_selection: selection.picks }),
      expected_model_fingerprints: selection.fingerprints(),
    });
    createdId.current = created.id;
    client.setQueryData(["task", created.id], created);
    return { id: created.id, wasNew: true };
  }

  type Action =
    | {
        kind: "send";
        text: string;
        file: File | null;
        review?: Schema["ConfirmationRequest"];
      }
    | { kind: "url"; url: string }
    | { kind: "confirm"; review: Schema["ConfirmationRequest"] };

  const action = useMutation({
    retry: false,
    mutationFn: async (value: Action) => {
      await selection.beforeSend();
      if (value.kind === "send") {
        setPendingTurn({
          text: value.text || undefined,
          filename: value.file?.name,
          fileSize: value.file?.size,
        });
        if (value.file) {
          const { id } = await ensureTask();
          try {
            await api.uploadAttachment(id, value.file, value.text || undefined);
          } catch (error) {
            if (!taskId && active.current) {
              navigate(`/tasks/${encodeURIComponent(id)}/chat`, {
                replace: true,
                state: {
                  draftText: value.text,
                  draftError:
                    error instanceof Error ? error.message : "上传失败",
                } satisfies DraftCarryState,
              });
              return { kind: "redirected" as const, id };
            }
            throw error;
          }
          return { kind: value.kind, id };
        }

        const { id, wasNew } = await ensureTask(value.text);
        if (!wasNew) {
          await api.addMessage(id, {
            text: value.text,
            reviewed_goal: value.review,
          });
        }
        return { kind: value.kind, id };
      }

      if (value.kind === "url") {
        setPendingTurn({ url: value.url });
        const { id } = await ensureTask();
        try {
          await api.importUrl(id, value.url);
        } catch (error) {
          if (!taskId && active.current) {
            navigate(`/tasks/${encodeURIComponent(id)}/chat`, {
              replace: true,
              state: {
                draftText: text,
                draftUrl: value.url,
                draftShowUrl: true,
                draftError:
                  error instanceof Error ? error.message : "导入失败",
              } satisfies DraftCarryState,
            });
            return { kind: "redirected" as const, id };
          }
          throw error;
        }
        return { kind: value.kind, id };
      }

      const { id } = await ensureTask();
      await api.confirmGoal(id, value.review);
      return { kind: value.kind, id };
    },
    onSuccess: ({ kind, id }) => {
      setPendingTurn(null);
      if (kind === "redirected") return;
      if (kind === "send") {
        setText("");
        setStagedFile(null);
      }
      if (kind === "url") {
        setUrl("");
        setShowUrl(false);
      }
      setInputError("");
      if (!taskId && active.current) {
        navigate(`/tasks/${encodeURIComponent(id)}/chat`, {
          replace: true,
          state:
            kind === "url" && text
              ? ({ draftText: text } satisfies DraftCarryState)
              : undefined,
        });
      }
    },
    onError: (error) => {
      if (error instanceof ApiRequestError && error.detail?.code === "model_revision_conflict") {
        void selection.query.refetch();
      }
      setPendingTurn(null);
    },
    onSettled: async () => {
      if (createdId.current) await refresh(createdId.current);
    },
  });

  const card = goal.data;
  const frozen =
    !!card &&
    task.data?.goal_version?.content_hash === card.content_hash &&
    task.data.goal_version.object_id === card.goal_id &&
    task.data.goal_version.version === card.version &&
    task.data.status !== "CREATED" &&
    task.data.waiting_reason !== "confirm_goal";
  const currentDraft = !!card && !!task.data && card.task_id === taskId &&
    (!task.data.goal_version || card.version > task.data.goal_version.version);
  const refreshing = goal.isFetching || task.isFetching || goal.isError || task.isError;
  const canConfirm = currentDraft && !refreshing && !editing && task.data.waiting_reason === "confirm_goal";
  const busy = action.isPending || !!editing;
  const modelPicker = <ModelPicker selection={selection} input={textareaRef} disabled={!taskId && busy}
    activeRole={task.data?.status === "EXECUTING" || (task.data?.latest_run_id && task.data.status !== "RESEARCHING")
      ? "execution" : "research"} />;
  const readOnly =
    !!task.data &&
    task.data.status !== "CREATED" &&
    task.data.waiting_reason !== "confirm_goal";

  function stageFiles(files: FileList | null) {
    if (!files?.length || busy || readOnly) return;
    if (files.length > 1) {
      setInputError("请每次上传一个附件。");
      return;
    }
    const file = files[0];
    if (file.size > 16 * 1024 * 1024) {
      setInputError("附件不能超过 16 MiB。");
      return;
    }
    setInputError("");
    setStagedFile(file);
    textareaRef.current?.focus();
  }

  function reviewed(): Schema["ConfirmationRequest"] | undefined {
    return canConfirm && card && task.data
      ? { reviewed: goalReference(card), expected_revision: task.data.revision }
      : undefined;
  }

  function handleSend() {
    const value = text.trim();
    if ((!value && !stagedFile) || busy || readOnly) return;
    setInputError("");

    const isConfirmation =
      !stagedFile &&
      confirmationPhrases.has(value.replace(/[.。!！]+$/, "").toLowerCase());
    const review = isConfirmation ? reviewed() : undefined;
    if (isConfirmation && (!review || review.expected_revision !== typedReview.current?.expected_revision ||
        review.reviewed.content_hash !== typedReview.current.reviewed.content_hash)) {
      setInputError("请先补全并审阅当前目标卡片，再重新输入确认内容。");
      return;
    }
    action.mutate({ kind: "send", text: value, file: stagedFile, review });
  }

  function handleImportUrl() {
    const value = url.trim();
    if (!value || busy || readOnly) return;
    setInputError("");
    action.mutate({ kind: "url", url: value });
  }

  async function handleEditGoal(update: Schema["GoalUpdateRequest"]) {
    try {
      const saved = await api.updateGoal(taskId!, update);
      client.setQueryData(["goal", taskId], saved);
    } finally {
      await refresh(taskId!);
    }
  }

  const denied = action.error instanceof ApiRequestError && action.error.detail?.code === "outbound_denied";
  const grant = useTaskConsent(taskId, denied);
  const state = grant.data?.state;
  const denial = denied && !grant.isFetching && !grant.isError && (state === "exhausted" || state === "mismatch")
    ? consentStatus[state] + " 请先核对已保存的消息。"
    : "";
  const combinedError =
    inputError || denial ||
    (action.isError
      ? action.error instanceof ApiRequestError && action.error.status === 409 && action.error.detail?.code !== "invalid_model_settings" &&
          action.error.detail?.code !== "model_revision_conflict"
        ? `目标或任务状态已变化，已重新读取。请核对最新版本后再次确认。${action.error.message}`
        : action.error.message
      : "");

  const dropHandlers = {
    onDragOver: (event: React.DragEvent<HTMLDivElement>) => {
      if (!event.dataTransfer.types.includes("Files")) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = busy || readOnly ? "none" : "copy";
      setDragging(!busy && !readOnly);
    },
    onDragLeave: (event: React.DragEvent<HTMLDivElement>) => {
      const next = event.relatedTarget;
      if (!(next instanceof Node && event.currentTarget.contains(next))) {
        setDragging(false);
      }
    },
    onDrop: (event: React.DragEvent<HTMLDivElement>) => {
      if (!event.dataTransfer.files.length) return;
      event.preventDefault();
      setDragging(false);
      stageFiles(event.dataTransfer.files);
    },
  };

  // =========================================================================
  // LANDING STATE: ChatGPT / Claude-style Centered Empty Conversation
  // =========================================================================
  if (!taskId) {
    return (
      <div
        {...dropHandlers}
        className="relative flex h-full min-h-0 flex-1 flex-col overflow-y-auto"
      >
        {/* Minimal floating sidebar expand trigger when sidebar is collapsed */}
        {!sidebarOpen && (
          <div className="sticky top-0 z-10 flex h-12 shrink-0 items-center px-4">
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

        <div className="mx-auto flex w-full max-w-3xl flex-1 flex-col justify-center px-4 py-10 sm:px-6">
          <div className="mb-7 text-center">
            <div className="mx-auto mb-4 flex h-11 w-11 items-center justify-center rounded-2xl border border-indigo-400/30 bg-indigo-500/12 text-indigo-300 shadow-[inset_0_1px_0_rgba(255,255,255,0.12)]">
              <FlaskConical className="h-5 w-5" aria-hidden="true" />
            </div>
            <h1 className="text-2xl font-semibold tracking-[-0.03em] text-[#F3F4F6] sm:text-3xl">
              今天要排查什么故障？
            </h1>
            <p className="mx-auto mt-2 max-w-xl text-[13.5px] leading-relaxed text-[#8B94A8]">
              描述报错现象、粘贴堆栈或拖入复现材料，Research Agent 会整理可验证的目标卡片并推进隔离复现。
            </p>
          </div>

          <ChatComposer modelPicker={modelPicker}
            landing
            textareaRef={textareaRef}
            text={text}
            onTextChange={setText}
            onSend={handleSend}
            stagedFile={stagedFile}
            onSelectFile={stageFiles}
            onRemoveFile={() => setStagedFile(null)}
            url={url}
            onUrlChange={setUrl}
            showUrl={showUrl}
            onToggleUrl={setShowUrl}
            onImportUrl={handleImportUrl}
            busy={busy}
            readOnly={false}
            placeholder="描述遇到的问题、粘贴报错堆栈，或拖入样本文件…"
            error={combinedError}
          />

          {/* Compact Starter Prompt Suggestions */}
          <div className="mt-5 grid grid-cols-1 gap-2 sm:grid-cols-2">
            {starterPrompts.map((item) => (
              <button
                key={item.label}
                type="button"
                disabled={busy}
                onClick={() => {
                  setText(item.prompt);
                  setInputError("");
                  textareaRef.current?.focus();
                }}
                className="group flex items-center justify-between gap-3 rounded-xl border border-[#1D2332] bg-[#0F131C]/80 px-3.5 py-2.5 text-left transition-all hover:border-indigo-400/35 hover:bg-[#141926] disabled:opacity-50"
              >
                <div className="min-w-0">
                  <span className="inline-block font-mono text-[10px] text-indigo-300/90">
                    {item.tag}
                  </span>
                  <p className="truncate text-[12.5px] font-medium text-[#D4DCEB] group-hover:text-white">
                    {item.label}
                  </p>
                </div>
                <ArrowRight
                  className="h-3.5 w-3.5 shrink-0 text-[#555F75] transition-transform group-hover:translate-x-0.5 group-hover:text-indigo-300"
                  aria-hidden="true"
                />
              </button>
            ))}
          </div>
        </div>

        {/* Drag Overlay */}
        {dragging && (
          <div className="pointer-events-none absolute inset-3 z-30 flex flex-col items-center justify-center rounded-2xl border-2 border-dashed border-indigo-400/70 bg-[#0D111C]/85 backdrop-blur-xs">
            <Upload className="mb-2 h-7 w-7 text-indigo-300" aria-hidden="true" />
            <p className="text-sm font-medium text-[#F3F4F6]">
              释放文件以附加到对话
            </p>
            <p className="mt-1 text-xs text-[#8B94A8]">每次一个文件，实验输入合计最多 16 MiB</p>
          </div>
        )}
      </div>
    );
  }

  // =========================================================================
  // ACTIVE CONVERSATION STATE: Chat Stream + Collapsible Goal Artifact Drawer
  // =========================================================================
  if (task.isPending) {
    return (
      <div className="mx-auto w-full max-w-3xl p-6">
        <Skeleton />
      </div>
    );
  }
  if (task.isError) {
    return (
      <div className="mx-auto w-full max-w-3xl p-6">
        <ErrorNotice
          message={task.error.message}
          retry={() => void task.refetch()}
        />
      </div>
    );
  }

  return (
    <div
      {...dropHandlers}
      className="relative flex min-h-0 flex-1 overflow-hidden"
    >
      {/* Left/Center: Scrollable Conversation Feed + Docked Bottom Composer */}
      <div className="flex min-h-0 min-w-0 flex-1 flex-col">
        {/* Scrollable Transcript */}
        <div
          ref={transcriptRef}
          className="flex-1 overflow-y-auto px-4 py-6 sm:px-6"
        >
          <div className="mx-auto w-full max-w-3xl space-y-6">
            {task.data?.origin && <div className="space-y-1 rounded-xl border border-border bg-surface p-3 text-xs text-ink-secondary [overflow-wrap:anywhere]">
              <p>克隆自 <Link className="text-indigo-300 underline"
                to={`/tasks/${encodeURIComponent(task.data.origin.task_id)}/` + (task.data.origin.source_run_id
                  ? "report?run=" + encodeURIComponent(task.data.origin.source_run_id) : "research")}>
                {task.data.origin.task_id} · 目标 v{task.data.origin.goal_version.version}
                {task.data.origin.package_version && " · 资料包 v" + task.data.origin.package_version.version}
                {task.data.origin.source_run_id && " · 运行 " + task.data.origin.source_run_id}
              </Link> · 已复制 {task.data.origin.copied_inputs.length} 个附件</p>
              {task.data.origin.copied_inputs.length > 0 && <p>已复制 · {task.data.origin.copied_inputs.join("、")}</p>}
              {task.data.origin.skipped_inputs.length > 0 && <p className="text-amber-200">
                以下附件已过期或无法校验，请重新上传 · {task.data.origin.skipped_inputs.join("、")}
              </p>}
            </div>}
            {messages.isPending && <Skeleton />}
            {messages.isError && (
              <ErrorNotice
                message={messages.error.message}
                retry={() => void messages.refetch()}
              />
            )}

            {messages.data?.length === 0 && !pendingTurn && (
              <div className="py-16 text-center">
                <p className="text-sm font-medium text-[#CBD5E1]">
                  开始和 Research Agent 对话
                </p>
                <p className="mt-1 text-xs text-[#7C859B]">
                  补充报错堆栈、预期行为，或上传复现样本与公开讨论链接。
                </p>
              </div>
            )}

            {messages.data?.map((message) => (
              <MessageRow key={message.message_id} message={message} />
            ))}

            <ResearchActivity chat expanded />

            {/* Optimistic Pending Turn & Agent Thinking Feedback */}
            {pendingTurn && (
              <div className="space-y-5">
                <div className="flex justify-end">
                  <div className="max-w-[85%] space-y-1.5 rounded-2xl rounded-br-sm border border-indigo-400/20 bg-[#182034]/75 px-4 py-3 text-[14px] text-[#E5E7EB]/90">
                    {pendingTurn.text && (
                      <p className="whitespace-pre-wrap break-words">
                        {pendingTurn.text}
                      </p>
                    )}
                    {pendingTurn.filename && (
                      <div className="inline-flex items-center gap-1.5 rounded-lg border border-indigo-400/25 bg-[#0F1422] px-2.5 py-1 text-xs">
                        <FileText className="h-3.5 w-3.5 text-indigo-300" />
                        <span className="font-mono text-[11px]">
                          {pendingTurn.filename}
                        </span>
                        {pendingTurn.fileSize != null && (
                          <span className="text-[10px] text-[#8B94A8]">
                            {formatFileSize(pendingTurn.fileSize)}
                          </span>
                        )}
                      </div>
                    )}
                    {pendingTurn.url && (
                      <p className="break-all text-xs text-indigo-200">
                        正在导入：{pendingTurn.url}
                      </p>
                    )}
                  </div>
                </div>
                <div className="flex items-center gap-3 text-xs text-[#8B94A8]">
                  <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border border-indigo-400/25 bg-indigo-500/12 text-indigo-300">
                    <Bot className="h-4 w-4 animate-pulse" aria-hidden="true" />
                  </span>
                  <span className="inline-flex items-center gap-2">
                    <Sparkles
                      className="h-3.5 w-3.5 animate-pulse text-indigo-400"
                      aria-hidden="true"
                    />
                    Research Agent 正在整理事实与目标…
                  </span>
                </div>
              </div>
            )}
          </div>
        </div>

        {/* Contextual Action Strip + Docked Composer */}
        <div className="shrink-0 bg-gradient-to-t from-[#090B10] via-[#090B10] to-transparent px-4 pb-4 pt-2 sm:px-6">
          <div className="mx-auto w-full max-w-3xl space-y-2.5">
            {/* Inline Confirmation Prompt when Goal Card is ready */}
            {canConfirm && card && (
              <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-indigo-400/30 bg-indigo-500/10 px-3.5 py-2.5 text-xs">
                <div className="flex items-center gap-2 text-indigo-100">
                  <Target
                    className="h-4 w-4 shrink-0 text-indigo-300"
                    aria-hidden="true"
                  />
                  <span>
                    目标卡片 <strong>v{card.version}</strong> 已就绪，审阅无误后可启动研究
                  </span>
                </div>
                <div className="flex items-center gap-2">
                  {!goalPanelOpen && (
                    <Button
                      size="sm"
                      variant="secondary"
                      onClick={() => setGoalPanelOpen(true)}
                    >
                      查看目标卡片
                    </Button>
                  )}
                  <Button
                    size="sm"
                    variant="primary"
                    disabled={busy}
                    onClick={() => {
                      const review = reviewed();
                      if (review) action.mutate({ kind: "confirm", review });
                    }}
                  >
                    确认目标
                    <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
                  </Button>
                </div>
              </div>
            )}

            {/* Frozen Handoff Bar or Active Composer */}
            {frozen && card ? (
              <div
                role="status"
                className="flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-emerald-500/30 bg-emerald-500/10 px-4 py-3 text-sm text-emerald-100"
              >
                <span>
                  目标 v{card.version} 已冻结，研究已解锁，当前对话转为只读。
                </span>
                {modelPicker}
                <Link
                  to={`/tasks/${encodeURIComponent(taskId)}/research`}
                  className="inline-flex items-center gap-1.5 rounded-lg bg-[#4F46E5] px-3.5 py-1.5 text-xs font-medium text-white transition-colors hover:bg-[#4338CA]"
                >
                  查看研究阶段
                  <ArrowRight className="h-3.5 w-3.5" aria-hidden="true" />
                </Link>
              </div>
            ) : readOnly ? (
              <div className="rounded-xl border border-[#1E2433] bg-[#11151E] px-4 py-3 text-center text-xs text-[#8B94A8]">
                当前任务已进入后续阶段，目标对话只读。可通过顶部阶段条切换查看进展。
                {modelPicker}
              </div>
            ) : (
              <ChatComposer modelPicker={modelPicker}
                textareaRef={textareaRef}
                text={text}
                onTextChange={value => {
                  typedReview.current = reviewed();
                  setText(value);
                }}
                onSend={handleSend}
                stagedFile={stagedFile}
                onSelectFile={stageFiles}
                onRemoveFile={() => setStagedFile(null)}
                url={url}
                onUrlChange={setUrl}
                showUrl={showUrl}
                onToggleUrl={setShowUrl}
                onImportUrl={handleImportUrl}
                busy={busy}
                readOnly={readOnly}
                placeholder="继续补充报错现象、环境版本，或发送「确认目标」…"
                error={combinedError}
              />
            )}
          </div>
        </div>
      </div>

      {editing && card && (
        <Suspense fallback={<Dialog title="编辑目标草稿" onDismiss={() => setEditing(undefined)}><Skeleton /></Dialog>}>
          <GoalEditor base={editing} card={card} task={task.data} refreshing={refreshing}
            onSave={handleEditGoal} onClose={() => setEditing(undefined)} />
        </Suspense>
      )}

      {/* Right Collapsible Artifact Drawer (Desktop Side-by-Side / Mobile Slide-Over) */}
      {goalPanelOpen && (
        <>
          <div
            aria-hidden="true"
            className="fixed inset-0 z-40 bg-black/60 backdrop-blur-xs lg:hidden"
            onClick={() => setGoalPanelOpen(false)}
          />
          <div className="fixed inset-y-0 right-0 z-50 flex w-full max-w-md flex-col border-l border-[#1A202D] lg:static lg:z-auto lg:w-[390px] lg:max-w-none lg:shrink-0 xl:w-[430px]">
            <GoalArtifactPanel
              taskId={taskId}
              task={task.data}
              card={card}
              isPending={goal.isPending}
              isError={goal.isError}
              errorMessage={goal.error?.message}
              onRetry={() => void goal.refetch()}
              frozen={frozen}
              canConfirm={canConfirm}
              busy={busy}
              onConfirm={() => {
                const review = reviewed();
                if (review) action.mutate({ kind: "confirm", review });
              }}
              onEditGoal={currentDraft && !readOnly && !refreshing ? () =>
                setEditing({ card, revision: task.data.revision, locked: !!task.data.goal_version }) : undefined}
              onClose={() => setGoalPanelOpen(false)}
            />
          </div>
        </>
      )}

      {/* Drag Overlay */}
      {dragging && (
        <div className="pointer-events-none absolute inset-3 z-30 flex flex-col items-center justify-center rounded-2xl border-2 border-dashed border-indigo-400/70 bg-[#0D111C]/85 backdrop-blur-xs">
          <Upload className="mb-2 h-7 w-7 text-indigo-300" aria-hidden="true" />
          <p className="text-sm font-medium text-[#F3F4F6]">
            释放文件以附加到当前对话
          </p>
          <p className="mt-1 text-xs text-[#8B94A8]">每次一个文件，实验输入合计最多 16 MiB</p>
        </div>
      )}
    </div>
  );
}
