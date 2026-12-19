import { consentStatus, useTaskConsent } from "./OutboundConsent";
import { ModelPicker, useModelSelection } from "./ModelPicker";
import { ReasoningPreview } from "./ReasoningPreview";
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
  RotateCcw,
  Sparkles,
  Target,
  Upload as UploadIcon,
} from "lucide-react";
import { acceptMessage, mergeMessages, type LiveTurn } from "./clarification";
import { appendFiles, clearDraft, draftKey, prepareUploads, useDraft, type Upload } from "./composerDraft";
import { api, artifactUrl, ApiRequestError, type Submission } from "./api/client";
import { goalReference, type Schema } from "./api/contracts";
import { formatFileSize, taskTitle } from "./display";
import { ChatComposer } from "./ChatComposer";
import { Dialog } from "./Dialog";
import { GoalArtifactPanel } from "./GoalArtifactPanel";
import { Transcript } from "./Transcript";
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
    label: "CSV 里有空编号时导入失败",
    prompt: [
      "我每天都要把一份 CSV 导进系统。以前每行都有编号，这两天有人把几条记录的 id 留空了，导入脚本就报错了，整批数据都进不去。",
      "这些空着的编号后面会再补，不能把整行删掉，也不能直接填 0，因为 0 本身就是一个有效编号。下游用的是 pandas 的可空整数列，其他编号和行顺序也得保留。",
      "我把脚本和一小份样本附上了。线上用的是 Python 3.11、pandas 2.2.3 和 NumPy 1.26.4，暂时不能换版本。帮我看看能不能只改 load_ids，跑一下样本，再换一份有负数、0 和空值的数据试试。",
    ].join("\n\n"),
  },
  {
    tag: "依赖冲突",
    label: "升级 NumPy 后无法导入 OpenCV",
    prompt: [
      "我有个用 Python 和 OpenCV 写的图像处理程序，之前一直运行得好好的。最近因为其他功能需要，升级了一下 NumPy，结果现在程序启动的时候就报错了，好像是 cv2 导入失败。",
      "我用的是 Python 3.11，目前项目里还有其他地方依赖现在的 OpenCV 版本，所以这两个版本最好都不要动。",
      "我把能复现问题的代码和依赖文件发给你了，帮我看看是什么原因，尽量用最小的改动解决，并且实际跑一下，确认修复之后图像处理的结果也是正确的。",
    ].join("\n\n"),
  },
  {
    tag: "配置排错",
    label: ".env 里改了端口却没生效",
    prompt: [
      "我在本地把服务端口写进了 .env，明明填的是 9100，启动时却还是用 8000。项目里还有一份大家共用的 config.yaml，里面写的是 8200。我检查过了，这次启动前没有单独设置 PORT。",
      "我们部署时会直接传 PORT，这个值应该优先。平时在自己电脑上用 .env，没配的时候才用公共配置，都没填才用 8000。",
      "我把读取配置的代码和两个配置文件都附上了。环境是 Python 3.11，机器不能联网，也装不了新包。麻烦只改 load_port，保留原来的调用方式和断言，实际试一下这几种情况，不用启动服务。",
    ].join("\n\n"),
  },
  {
    tag: "编码异常",
    label: "Windows 导出的 CSV 找不到 id 列",
    prompt: [
      "同事在 Windows 上导出了一份订单 CSV，我拿到 Linux 上用 Python 读取，程序却说找不到 id。表格打开后第一列明明就是 id，我自己之前做的那份 CSV 也一直能读。",
      "这两种文件以后都会收到，不能每次都让同事重新导出。编号 0 是有效的，中文城市名和订单顺序也不能变。我们用的是 Python 3.11，运行环境离线，只能用标准库。",
      "我把出问题的文件和脚本附上了。能帮我查一下，只改 load_rows，保留接口和原始文件吗？修好后麻烦跑一下附件，再拿一份普通的 UTF-8 文件试试。",
    ].join("\n\n"),
  },
];

interface DraftCarryState {
  draftText?: string;
  draftFiles?: Upload[];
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

function MessageRow({ taskId, message, summary, onRetry, retryDisabled }: {
  taskId?: string;
  message: Schema["TaskMessage"] | LiveTurn;
  summary?: string;
  onRetry?: () => void;
  retryDisabled?: boolean;
}) {
  const live = "reply_id" in message;
  if (!live && message.role === "user") {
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
              {message.attachments.map((attachment, index) => (
                <a href={taskId ? artifactUrl(taskId, attachment.artifact_id) : undefined} download={attachment.filename || true}
                  key={attachment.artifact_id}
                  className="inline-flex max-w-full items-center gap-2 rounded-lg border border-indigo-400/25 bg-[#0F1422] px-2.5 py-1.5 text-xs text-[#D4DCEB]"
                >
                  <Paperclip
                    className="h-3.5 w-3.5 shrink-0 text-indigo-300"
                    aria-hidden="true"
                  />
                  <span className="truncate font-mono text-[11px]">
                    {attachment.filename || "附件 " + (index + 1)}
                  </span>
                  <span className="shrink-0 text-[10px] text-[#8B94A8] tabular-nums">
                    {formatFileSize(attachment.size_bytes)}
                  </span>
                </a>
              ))}
            </div>
          )}
        </article>
      </div>
    );
  }

  return (
    <article
      id={`message-${live ? message.reply_id : message.message_id}`}
      aria-label={live ? "正在生成回复" : undefined}
      className="group flex min-w-0 items-start gap-3.5"
    >
      <span className="mt-0.5 flex h-7 w-7 shrink-0 items-center justify-center rounded-lg border border-indigo-400/25 bg-indigo-500/12 text-indigo-300">
        <Bot className="h-4 w-4" aria-hidden="true" />
      </span>
      <div className="min-w-0 flex-1 space-y-1.5">
        <div className="flex h-6 items-center gap-2 text-xs">
          <span className="font-medium text-[#E5E7EB]">Research Agent</span>
          {message.retry_of && <span className="text-ink-muted">重新生成</span>}
          {!live && (
            <>
              <time dateTime={message.created_at} className="font-mono text-[11px] text-[#6E778D] tabular-nums">
                {formatMessageTime(message.created_at)}
              </time>
              <div className="ml-auto">
                <CopyTextButton text={message.text} />
              </div>
            </>
          )}
        </div>
        {(live || summary || !!message.generation_steps?.length) && (
          <ReasoningPreview text={summary} turn={live ? message : undefined}
            steps={live ? message.steps : message.generation_steps ?? []} />
        )}
        {message.text && <MarkdownMessage text={message.text} streaming={live} />}
        {!live && message.generation_status && (
          <div className="flex flex-wrap items-center gap-2">
            <span className="inline-flex items-center gap-1.5 rounded-md border border-amber-300/15 bg-amber-400/5 px-2 py-1 text-[11px] text-amber-200">
              {message.generation_status === "stopped" ? "已停止" : "本轮失败 · 目标卡片未更新"}
            </span>
            {message.generation_status === "failed" && onRetry && (
              <button type="button" onClick={onRetry} disabled={retryDisabled}
                title="使用当前模型重试这条消息，保留原附件和导入内容"
                className="inline-flex items-center gap-1.5 rounded-md border border-indigo-300/25 bg-indigo-400/10 px-2.5 py-1 text-xs text-indigo-200 hover:bg-indigo-400/20 disabled:opacity-50">
                <RotateCcw className="size-3" aria-hidden="true" />重试
              </button>
            )}
          </div>
        )}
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
  const [files, setFiles] = useState<Upload[]>(carry?.draftFiles ?? []);
  const stagedFile = files[0]?.file ?? null;
  const uploads = useRef(files);
  uploads.current = files;
  const [url, setUrl] = useState(carry?.draftUrl ?? "");
  const [showUrl, setShowUrl] = useState(Boolean(carry?.draftShowUrl));
  const [inputError, setInputError] = useState(carry?.draftError ?? "");
  useEffect(() => {
    if (carry?.draftFiles || carry?.draftText || carry?.draftUrl) {
      navigate(location.pathname, {replace:true, state:null});
      void clearDraft(draftKey()).catch(() => {});
    }
  }, [carry, location.pathname, navigate]);
  const [editing, setEditing] = useState<{ card: Schema["GoalCardVersion"]; revision: number; locked: boolean }>();
  const [dragging, setDragging] = useState(false);
  const [pendingTurn, setPendingTurn] = useState<PendingTurn | null>(null);

  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const [intent, setIntent] = useState<Schema["ConfirmationRequest"]>();

  const task = useQuery({
    queryKey: ["task", taskId],
    queryFn: () => api.task(taskId!),
    enabled: !!taskId,
    retry: false,
  });

  const originId = task.data?.origin?.task_id;
  const originTask = useQuery({
    queryKey: ["tasks"],
    queryFn: () => api.tasks(),
    enabled: !!originId, retry: false, staleTime: 30_000,
    select: tasks => tasks.find(item => item.id === originId),
  });
  const messages = useQuery({
    queryKey: ["messages", taskId],
    queryFn: async () => mergeMessages(await api.messages(taskId!),
      client.getQueryData<Schema["TaskMessage"][]>(["messages", taskId])),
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

  async function refresh(id: string) {
    await Promise.all(
      ["task", "messages", "goal", "approvals", "consent"].map((key) =>
        client.invalidateQueries({ queryKey: [key, id] }),
      ),
    );
    await client.invalidateQueries({ queryKey: ["tasks"] });
    await client.invalidateQueries({ queryKey: ["dashboard"] });
  }

  const live = useQuery<LiveTurn | null>({
    queryKey: ["clarification", taskId], enabled: false, queryFn: () => null,
  }).data;
  const turnId = live?.turn_id ?? task.data?.clarification_id;
  const stop = useMutation({
    mutationFn: (turn: string) => api.stopClarification(taskId!, turn),
    onSuccess: async (_, turn) => {
      // The SSE end frame usually arrives first. Reconcile a disconnected client too.
      const current = client.getQueryData<LiveTurn>(["clarification", taskId]);
      if (current?.turn_id === turn || !current) {
        await refresh(taskId!);
        if (client.getQueryData<LiveTurn>(["clarification", taskId])?.turn_id === turn) {
          client.setQueryData(["clarification", taskId], null);
        }
      }
    },
  });

  type Action =
    | { kind: "send"; text: string; file: File | null; review?: Schema["ConfirmationRequest"] }
    | { kind: "url"; url: string }
    | { kind: "retry"; replyId: string }
    | { kind: "confirm"; review: Schema["ConfirmationRequest"] };

  const draft = useRef(text);
  useLayoutEffect(() => { draft.current = text; }, [text]);
  const sending = useRef<Submission | undefined>(undefined);
  const controller = useRef<AbortController | undefined>(undefined);
  const action = useMutation({
    retry: false,
    mutationFn: async (value: Action) => {
      await selection.beforeSend();
      if (value.kind === "retry") {
        await api.retryClarification(taskId!, value.replyId);
        return { id: taskId! };
      }
      if (value.kind === "confirm") {
        await api.confirmGoal(taskId!, value.review);
        return { id: taskId! };
      }
      const input = sending.current!;
      const firstText = value.kind === "send" && !value.file ? value.text : undefined;
      let id = createdId.current;
      if (!id) {
        const created = await api.createTask({
          ...(firstText && { prompt: firstText }),
          ...(Object.keys(selection.picks).length > 0 && { model_selection: selection.picks }),
          expected_model_fingerprints: selection.fingerprints(),
        }, input).catch(async error => {
          if (error instanceof ApiRequestError && error.status !== 409 && error.status < 500) throw error;
          // Our submission UUID is also the proposed task ID. A lost receipt is not a new task.
          const recovered = await api.task(input.id).catch(() => undefined);
          if (!recovered) throw error;
          return recovered;
        });
        id = createdId.current = created.id;
        client.setQueryData(["task", id], created);
        if (firstText) {
          const saved = created.initial_message ?? (await api.messages(id))[0];
          if (input.signal.aborted && created.clarification_id) {
            await api.stopClarification(id, created.clarification_id);
          }
          return { id, saved };
        }
      }
      const batch = value.kind === "send" && value.file && (files.length > 1 || files[0]?.token || files[0]?.error);
      const ids = batch ? await prepareUploads(id, files, next => {
        uploads.current = next;
        setFiles(next);
      }, input) : [];
      const request = value.kind === "url"
        ? api.importUrl(id, value.url, input)
        : ids.length ? api.addMessage(id, {text: value.text || files.map(u => u.file.name).join("、"), attachment_ids: ids}, input)
        : value.file ? api.uploadAttachment(id, value.file, value.text || undefined, input)
          : api.addMessage(id, { text: value.text, reviewed_goal: value.review }, input);
      const saved = await request.catch(async error => {
        if (error instanceof ApiRequestError && error.status !== 409 && error.status < 500) throw error;
        const rows = await api.messages(id).catch(() => []);
        const found = rows.find(m => m.message_id === input.id);
        if (!found) throw error;
        if (input.signal.aborted) await api.stopClarification(id, input.id);
        return found;
      });
      return { id, saved };
    },
    onSuccess: ({ id, saved }, value) => {
      if (saved) acceptMessage(client, id, saved, sending.current?.id);
      if (value.kind === "send") {
        setFiles([]);
        if (value.file && draft.current.trim() === value.text) { draft.current = ""; setText(""); }
      }
      if (!taskId) void clearDraft(draftKey()).catch(() => {});
      if (value.kind === "url") {
        setUrl("");
        setShowUrl(false);
      }
      setInputError("");
      if (!taskId && active.current) {
        navigate(`/tasks/${encodeURIComponent(id)}/chat`, {
          replace: true, state: { draftText: draft.current } satisfies DraftCarryState,
        });
      }
      if (value.kind === "retry") {
        // SSE can finish before the HTTP receipt. Read the current turn rather
        // than reviving a completed one from the original acknowledgement.
        return refresh(id);
      }
      if (value.kind === "confirm" || (value.kind === "send" && value.review)) {
        void refresh(id);
      } else {
        void client.invalidateQueries({ queryKey: ["tasks"] });
        void client.invalidateQueries({ queryKey: ["dashboard"] });
      }
    },
    onError: (error, value) => {
      if (error instanceof ApiRequestError && error.detail?.code === "model_revision_conflict") {
        void selection.query.refetch();
      }
      if (value.kind === "send") {
        const temp = sending.current?.id;
        if (taskId) client.setQueryData<Schema["TaskMessage"][]>(["messages", taskId],
          rows => rows?.filter(m => m.message_id !== temp));
        setText(previous => previous || value.text);
      }
      if (!taskId && createdId.current && active.current) {
        navigate(`/tasks/${encodeURIComponent(createdId.current)}/chat`, {
          replace: true, state: {
            draftText: draft.current || (value.kind === "send" ? value.text : ""),
            draftFiles: uploads.current,
            draftUrl: value.kind === "url" ? value.url : undefined,
            draftShowUrl: value.kind === "url", draftError: error.message,
          } satisfies DraftCarryState,
        });
      } else if (taskId) void refresh(taskId);
      else if (active.current) navigate("/", { replace: true });
    },
    onSettled: () => {
      sending.current = undefined;
      controller.current = undefined;
      if (taskId || !createdId.current) setPendingTurn(null);
    },
  });

  const storageError = useDraft(draftKey(taskId), { text, files, url }, saved => {
    setText(saved.text);
    setFiles(saved.files);
    setUrl(saved.url ?? "");
    setShowUrl(!!saved.url);
  }, action.isPending);

  function send(value: Exclude<Action, { kind: "confirm" | "retry" }>) {
    if (sending.current) return;
    controller.current = new AbortController();
    const id = crypto.randomUUID().replaceAll("-", "");
    const previous = messages.data?.filter(m => m.role === "user").at(-1)?.message_id;
    sending.current = { id, signal: controller.current.signal,
      previous: taskId && (value.kind === "url" || value.file) ? previous ?? "" : undefined };
    if (value.kind === "send") {
      if (!value.file) { draft.current = ""; setText(""); }
      if (taskId && !value.file) {
        acceptMessage(client, taskId, { message_id: id, role: "user", text: value.text,
          attachments: [], created_at: new Date().toISOString() });
      } else setPendingTurn({ text: value.text, filename: value.file?.name, fileSize: value.file?.size });
    } else setPendingTurn({ url: value.url });
    action.mutate(value);
    if (!taskId) navigate(`/tasks/${id}/chat`, {
      replace: true, state: { startingChat: performance.timeOrigin },
    });
  }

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
  const canConfirm = currentDraft && !turnId && !action.isPending && !refreshing && !editing && task.data.waiting_reason === "confirm_goal";
  const retryFile = useMutation({
    mutationFn: (index: number) => prepareUploads(taskId!, [files[index]], ([item]) =>
      setFiles(old => old.map((u, i) => i === index ? item : u)),
      { id: crypto.randomUUID().replaceAll("-", ""), signal: new AbortController().signal }),
    onSuccess: () => { setInputError(""); action.reset(); },
    onError: err => setInputError(err.message),
  });
  const busy = action.isPending || !!editing || retryFile.isPending;
  const modelPicker = <ModelPicker selection={selection} input={textareaRef} disabled={!taskId && busy}
    activeRole={task.data?.status === "EXECUTING" || (task.data?.latest_run_id && task.data.status !== "RESEARCHING")
      ? "execution" : "research"} />;
  const readOnly =
    !!task.data &&
    task.data.status !== "CREATED" &&
    task.data.waiting_reason !== "confirm_goal";

  function stageFiles(files: FileList | null) {
    if (!files?.length || busy || readOnly) return;
    try {
      setFiles(appendFiles(uploads.current, files));
      setInputError("");
    } catch (error) {
      setInputError((error as Error).message);
    }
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
      (confirmationPhrases.has(value.replace(/[.。!！]+$/, "").toLowerCase()) ||
       /^(?:好的?[，, ]*|没问题[，, ]*)?(?:就这样(?:查|做|研究|开始)|可以开始(?:研究|排查)了?|开始研究|确认并继续|按这个目标(?:继续|研究))([！!。.]*)$/.test(value));
    const review = isConfirmation ? reviewed() : undefined;
    if (isConfirmation && (!review || review.expected_revision !== typedReview.current?.expected_revision ||
        review.reviewed.content_hash !== typedReview.current.reviewed.content_hash)) {
      setInputError("请先补全并审阅当前目标卡片，再重新输入确认内容。");
      return;
    }
    if (review) {
      setIntent(review);
      setText("");
      return;
    }
    setIntent(undefined);
    send({ kind: "send", text: value, file: stagedFile });
  }

  function handleImportUrl() {
    const value = url.trim();
    if (!value || busy || readOnly) return;
    setInputError("");
    send({ kind: "url", url: value });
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
    inputError || storageError || stop.error?.message || denial ||
    (action.isError && (taskId || !createdId.current)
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
  if (!taskId && !pendingTurn) {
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
            stagedFiles={files} onRetryFile={taskId ? i => retryFile.mutate(i) : undefined}
            onSelectFile={stageFiles}
            onRemoveFile={i => setFiles(old => old.filter((_, n) => n !== i))}
            url={url}
            onUrlChange={setUrl}
            showUrl={showUrl}
            onToggleUrl={setShowUrl}
            onImportUrl={handleImportUrl}
            busy={busy}
            readOnly={false}
            placeholder="用自己的话描述现象和预期结果，也可以拖入样本文件…"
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
            <UploadIcon className="mb-2 h-7 w-7 text-indigo-300" aria-hidden="true" />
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
  if (taskId && task.isPending) {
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

  // Keep the same keyed row when SSE hands off to the persisted reply. This
  // preserves the reader's scroll position and their choice to collapse it.
  const saved = messages.data ?? [];
  const retried = new Set(saved.filter(m => m.retry_of && m.generation_status !== "stopped").map(m => m.retry_of));
  const transcript = live && !saved.some(row => row.message_id === live.reply_id)
    ? [...saved, live]
    : saved;

  return (
    <div
      {...dropHandlers}
      className="relative flex min-h-0 flex-1 overflow-hidden"
    >
      {/* Left/Center: Scrollable Conversation Feed + Docked Bottom Composer */}
      <div className="flex min-h-0 min-w-0 flex-1 flex-col">
        {/* Scrollable Transcript */}
        <Transcript
          className="flex-1 overflow-y-auto px-4 py-6 sm:px-6"
        >
          <div className="mx-auto w-full max-w-3xl space-y-6">
            {task.data?.origin && <div className="space-y-1 rounded-xl border border-border bg-surface p-3 text-xs text-ink-secondary [overflow-wrap:anywhere]">
              <p>克隆自 <Link className="text-indigo-300 underline"
                to={`/tasks/${encodeURIComponent(task.data.origin.task_id)}/` + (task.data.origin.source_run_id
                  ? "report?run=" + encodeURIComponent(task.data.origin.source_run_id) : "research")}>
                {originTask.data && originTask.data.title !== originId ? taskTitle(originTask.data) : "查看原任务"} · 目标 v{task.data.origin.goal_version.version}
                {task.data.origin.package_version && " · 资料包 v" + task.data.origin.package_version.version}
                {task.data.origin.source_run_id && " · 查看原始运行"}
              </Link> · 已复制 {task.data.origin.copied_inputs.length} 个附件</p>
              {task.data.origin.copied_inputs.length > 0 && <p>已复制 · {task.data.origin.copied_inputs.join("、")}</p>}
              {task.data.origin.skipped_inputs.length > 0 && <p className="text-amber-200">
                以下附件已过期或无法校验，请重新上传 · {task.data.origin.skipped_inputs.join("、")}
              </p>}
            </div>}
            {taskId && messages.isPending && !pendingTurn && <Skeleton />}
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

            {transcript.map((message) => {
              const id = "reply_id" in message ? message.reply_id : message.message_id;
              return (
                <MessageRow key={id} taskId={taskId} message={message}
                  onRetry={!readOnly && taskId && !retried.has(id)
                    ? () => action.mutate({ kind: "retry", replyId: id }) : undefined}
                  retryDisabled={busy || !!turnId || stop.isPending}
                  summary={live?.reply_id === id ? live.reasoning
                    : client.getQueryData<string>(["replyProgress", taskId, id])} />
              );
            })}

            {taskId && <ResearchActivity chat expanded />}

            {/* Optimistic Pending Turn & Agent Thinking Feedback */}
            {pendingTurn && !messages.data?.some(m => m.message_id === sending.current?.id) && (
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
                    {pendingTurn.filename ? "正在上传附件…" : pendingTurn.url ? "正在获取公开讨论…" : "正在保存消息…"}
                  </span>
                </div>
              </div>
            )}
          </div>
        </Transcript>

        {/* Contextual Action Strip + Docked Composer */}
        <div className="shrink-0 bg-gradient-to-t from-[#090B10] via-[#090B10] to-transparent px-4 pb-4 pt-2 sm:px-6">
          <div className="mx-auto w-full max-w-3xl space-y-2.5">
            {/* Inline Confirmation Prompt when Goal Card is ready */}
            {intent && card && !frozen && <section className="rounded-xl border border-indigo-400/30 bg-[#161d30] p-4 text-sm">
              <strong>确认研究目标 · v{card.version}</strong>
              <p className="mt-2 text-ink-secondary">{card.goal.value}</p>
              <p className="my-2 text-ink-secondary">预期行为 · {card.expected_behavior.value}</p>
              {intent.expected_revision !== task.data?.revision || intent.reviewed.content_hash !== card.content_hash
                ? <p>目标已更新，请重新审阅。</p>
                : <Button size="sm" variant="primary" disabled={!canConfirm}
                    onClick={() => action.mutate({ kind: "confirm", review: intent })}>确认并启动研究</Button>}
              <button className="ml-3 text-xs text-ink-secondary" onClick={() => setIntent(undefined)}>继续补充</button>
            </section>}
            {!intent && canConfirm && card && (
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

            {turnId && card && <p className="text-xs text-indigo-200">目标卡片正在更新，完成后请重新审阅。</p>}
            {/* Frozen Handoff Bar or Active Composer */}
            {frozen && card && taskId ? (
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
                onStop={turnId && taskId ? () => stop.mutate(turnId) : undefined}
                onCancelSubmission={action.isPending && controller.current
                  ? () => controller.current?.abort() : undefined}
                stopping={stop.isPending}
                textareaRef={textareaRef}
                text={text}
                onTextChange={value => {
                  typedReview.current = reviewed();
                  setText(value);
                }}
                onSend={handleSend}
                stagedFiles={files} onRetryFile={taskId ? i => retryFile.mutate(i) : undefined}
                onSelectFile={stageFiles}
                onRemoveFile={i => setFiles(old => old.filter((_, n) => n !== i))}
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

      {editing && card && task.data && (
        <Suspense fallback={<Dialog title="编辑目标草稿" onDismiss={() => setEditing(undefined)}><Skeleton /></Dialog>}>
          <GoalEditor base={editing} card={card} task={task.data} refreshing={refreshing}
            onSave={handleEditGoal} onClose={() => setEditing(undefined)} />
        </Suspense>
      )}

      {/* Right Collapsible Artifact Drawer (Desktop Side-by-Side / Mobile Slide-Over) */}
      {taskId && task.data && goalPanelOpen && (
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
              onEditGoal={currentDraft && !turnId && !readOnly && !refreshing ? () =>
                setEditing({ card, revision: task.data.revision, locked: !!task.data.goal_version }) : undefined}
              onClose={() => setGoalPanelOpen(false)}
            />
          </div>
        </>
      )}

      {/* Drag Overlay */}
      {dragging && (
        <div className="pointer-events-none absolute inset-3 z-30 flex flex-col items-center justify-center rounded-2xl border-2 border-dashed border-indigo-400/70 bg-[#0D111C]/85 backdrop-blur-xs">
          <UploadIcon className="mb-2 h-7 w-7 text-indigo-300" aria-hidden="true" />
          <p className="text-sm font-medium text-[#F3F4F6]">
            释放文件以附加到当前对话
          </p>
          <p className="mt-1 text-xs text-[#8B94A8]">每次一个文件，实验输入合计最多 16 MiB</p>
        </div>
      )}
    </div>
  );
}
