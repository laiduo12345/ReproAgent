import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useLocation, useSearchParams } from "react-router-dom";
import {
  ArrowRight,
  Bot,
  Link2,
  MessageSquare,
  Paperclip,
  Send,
  Target,
  User,
} from "lucide-react";
import { api, ApiRequestError } from "./api/client";
import { goalReference, type Schema } from "./api/contracts";
import { useGoalStream } from "./useGoalStream";
import {
  Button,
  EmptyState,
  ErrorNotice,
  FactLevelTag,
  Panel,
  Skeleton,
  StatusBadge,
  VersionTag,
} from "./components";

const fieldClass =
  "w-full rounded-lg border border-[#262E42] bg-[#131823] p-3 text-sm text-[#E5E7EB] placeholder:text-[#6E778D] focus:border-indigo-400 focus:outline-none";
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

export function RealHomeChat({
  onResetSession,
  onOpenManualCreate,
}: {
  onResetSession: () => void;
  onOpenManualCreate: () => void;
}) {
  const [params, setParams] = useSearchParams();
  const taskId = params.get("task") || undefined;
  const location = useLocation();
  // Preserve the composer only when replacing a blank chat with its own new task.
  const conversationKey = location.state?.conversationKey ?? location.key;
  return (
    <div className="space-y-5">
      <header
        className={
          taskId
            ? "flex flex-wrap items-center justify-between gap-3"
            : "mx-auto flex max-w-3xl flex-col items-center gap-4 pt-8 text-center"
        }
      >
        <div>
          <h1 className="text-2xl font-semibold text-[#F3F4F6]">
            从问题开始，建立可验证的目标
          </h1>
          <p className="mt-2 text-sm text-[#8B94A8]">
            描述实际现象与预期结果，上传复现材料，再审阅并确认目标。
          </p>
        </div>
        <div className="flex gap-2">
          <Button
            onClick={() => {
              setParams({});
              onResetSession();
            }}
          >
            新对话
          </Button>
          <Button onClick={onOpenManualCreate}>表单建单</Button>
        </div>
      </header>
      <GoalConversation
        key={conversationKey}
        taskId={taskId}
        onTaskCreated={(id) =>
          setParams({ task: id }, { replace: true, state: { conversationKey } })
        }
      />
    </div>
  );
}

export function GoalConversation({
  taskId,
  onTaskCreated,
}: {
  taskId?: string;
  onTaskCreated?: (id: string) => void;
}) {
  const client = useQueryClient();
  // Keep a successfully created task even if a following upload/import fails.
  const createdId = useRef(taskId);
  const active = useRef(false);
  useLayoutEffect(() => {
    active.current = true;
    return () => {
      active.current = false;
    };
  }, []);
  const [text, setText] = useState("");
  const [url, setUrl] = useState("");
  const [showUrl, setShowUrl] = useState(false);
  const [inputError, setInputError] = useState("");
  const [dragging, setDragging] = useState(false);
  const streamState = useGoalStream(taskId);
  const fileInput = useRef<HTMLInputElement>(null);
  const transcript = useRef<HTMLDivElement>(null);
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
        if (error instanceof ApiRequestError && error.status === 404)
          return null;
        throw error;
      }
    },
  });

  useEffect(() => {
    if (transcript.current)
      transcript.current.scrollTop = transcript.current.scrollHeight;
  }, [messages.data?.length]);

  async function refresh(id: string) {
    await Promise.all(
      ["task", "messages", "goal", "events"].map((key) =>
        client.invalidateQueries({ queryKey: [key, id] }),
      ),
    );
    await client.invalidateQueries({ queryKey: ["tasks"] });
    await client.invalidateQueries({ queryKey: ["dashboard"] });
  }

  async function ensureTask(prompt?: string) {
    if (createdId.current) return createdId.current;
    const created = await api.createTask(prompt ? { prompt } : {});
    createdId.current = created.id;
    client.setQueryData(["task", created.id], created);
    // A late response may populate its own cache, but must not navigate another chat.
    if (active.current) onTaskCreated?.(created.id);
    return created.id;
  }

  type Action =
    | { kind: "message"; text: string; review?: Schema["ConfirmationRequest"] }
    | { kind: "file"; file: File }
    | { kind: "url"; url: string }
    | { kind: "confirm"; review: Schema["ConfirmationRequest"] };
  const action = useMutation({
    retry: false,
    mutationFn: async (value: Action) => {
      const wasNew = !createdId.current;
      const id = await ensureTask(
        value.kind === "message" ? value.text : undefined,
      );
      if (value.kind === "message" && !wasNew)
        await api.addMessage(id, {
          text: value.text,
          reviewed_goal: value.review,
        });
      if (value.kind === "file") await api.uploadAttachment(id, value.file);
      if (value.kind === "url") await api.importUrl(id, value.url);
      if (value.kind === "confirm") await api.confirmGoal(id, value.review);
      return value.kind;
    },
    onSuccess: (kind) => {
      if (kind === "message") setText("");
      if (kind === "url") {
        setUrl("");
        setShowUrl(false);
      }
      setInputError("");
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
  const canConfirm =
    !!card &&
    !!task.data &&
    task.data.waiting_reason === "confirm_goal" &&
    !goal.isError &&
    !goal.isFetching &&
    !task.isFetching;
  const busy = action.isPending;
  const readOnly =
    !!task.data &&
    task.data.status !== "CREATED" &&
    task.data.waiting_reason !== "confirm_goal";
  function upload(files: FileList | null) {
    if (!files?.length || busy || readOnly) return;
    if (files.length > 1) {
      setInputError("请每次上传一个附件。");
      return;
    }
    const file = files[0];
    if (file.size > 20 * 1024 * 1024) {
      setInputError("附件不能超过 20 MiB。");
      return;
    }
    setInputError("");
    action.mutate({ kind: "file", file });
  }

  function reviewed(): Schema["ConfirmationRequest"] | undefined {
    return canConfirm && card && task.data
      ? { reviewed: goalReference(card), expected_revision: task.data.revision }
      : undefined;
  }
  function send() {
    const value = text.trim();
    if (!value || busy) return;
    setInputError("");
    const isConfirmation = confirmationPhrases.has(
      value.replace(/[.。!！]+$/, "").toLowerCase(),
    );
    const review = isConfirmation ? reviewed() : undefined;
    if (isConfirmation && !review) {
      setInputError("请先补全并审阅当前目标卡片，等待目标进入待确认状态。");
      return;
    }
    action.mutate({ kind: "message", text: value, review });
  }

  if (taskId && task.isPending) return <Skeleton />;
  if (task.isError)
    return (
      <ErrorNotice
        message={task.error.message}
        retry={() => void task.refetch()}
      />
    );

  return (
    <div
      className={`space-y-4 rounded-xl ${dragging ? "outline-2 outline-indigo-400" : ""}`}
      onDragOver={(event) => {
        if (!event.dataTransfer.types.includes("Files")) return;
        event.preventDefault();
        event.dataTransfer.dropEffect = busy || readOnly ? "none" : "copy";
        setDragging(!busy && !readOnly);
      }}
      onDragLeave={(event) => {
        const next = event.relatedTarget;
        if (!(next instanceof Node && event.currentTarget.contains(next))) {
          setDragging(false);
        }
      }}
      onDrop={(event) => {
        if (!event.dataTransfer.files.length) return;
        event.preventDefault();
        setDragging(false);
        upload(event.dataTransfer.files);
      }}
    >
      {task.data && (
        <div className="flex flex-wrap items-center justify-between gap-2 text-xs text-[#8B94A8]">
          <Link
            className="break-all text-indigo-300 hover:underline"
            to={`/tasks/${encodeURIComponent(task.data.id)}/chat`}
          >
            {task.data.title}
          </Link>
          <div className="flex items-center gap-3">
            <span role="status">{streamState}</span>
            <StatusBadge status={task.data.status} />
          </div>
        </div>
      )}
      {frozen && (
        <div
          role="status"
          className="rounded-xl border border-emerald-500/30 bg-emerald-500/10 p-4 text-sm text-emerald-200"
        >
          目标 v{card.version} 已冻结，研究已解锁。
          <Link
            className="ml-3 inline-flex items-center gap-1 underline"
            to={`/tasks/${encodeURIComponent(taskId!)}/research`}
          >
            查看研究阶段
            <ArrowRight className="h-4 w-4" />
          </Link>
        </div>
      )}
      <div
        className={
          taskId
            ? "grid grid-cols-1 items-start gap-5 lg:grid-cols-[1.22fr_0.9fr]"
            : "mx-auto max-w-3xl"
        }
      >
        <Panel
          title="问题澄清"
          subtitle="Research Agent · 事实提取与边界确认"
          icon={<MessageSquare className="h-4 w-4" />}
          footer={
            <div className="space-y-3">
              <form
                onSubmit={(event) => {
                  event.preventDefault();
                  send();
                }}
                className="space-y-2"
              >
                <textarea
                  aria-label="补充问题"
                  rows={4}
                  maxLength={50000}
                  className={fieldClass}
                  value={text}
                  disabled={busy || readOnly}
                  onChange={(event) => setText(event.target.value)}
                  placeholder={
                    "目标：修复 CSV 类型转换\n实际：id 列变成 float64\n预期：保留空值并使用 Int64"
                  }
                />
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="flex gap-2">
                    <Button
                      size="sm"
                      disabled={busy || readOnly}
                      onClick={() => fileInput.current?.click()}
                    >
                      <Paperclip className="h-3.5 w-3.5" />
                      添加附件
                    </Button>
                    <Button
                      size="sm"
                      disabled={busy || readOnly}
                      onClick={() => setShowUrl(!showUrl)}
                    >
                      <Link2 className="h-3.5 w-3.5" />
                      导入 URL
                    </Button>
                  </div>
                  <Button
                    size="sm"
                    type="submit"
                    variant="primary"
                    disabled={!text.trim() || busy || readOnly}
                  >
                    <Send className="h-3.5 w-3.5" />
                    {busy ? "处理中…" : "发送"}
                  </Button>
                </div>
              </form>
              <input
                ref={fileInput}
                type="file"
                aria-label="上传附件"
                className="sr-only"
                disabled={busy || readOnly}
                onChange={(event) => {
                  upload(event.target.files);
                  event.target.value = "";
                }}
              />
              {showUrl && (
                <form
                  className="flex flex-wrap gap-2"
                  onSubmit={(event) => {
                    event.preventDefault();
                    setInputError("");
                    action.mutate({ kind: "url", url: url.trim() });
                  }}
                >
                  <label
                    className="w-full text-xs text-[#8B94A8]"
                    htmlFor="source-url"
                  >
                    公开 GitHub Issue / 评论或 Stack Overflow 问答
                  </label>
                  <input
                    id="source-url"
                    type="url"
                    required
                    className={`${fieldClass} min-w-0 flex-1`}
                    value={url}
                    onChange={(event) => setUrl(event.target.value)}
                    placeholder="https://github.com/…/issues/…"
                    disabled={busy || readOnly}
                  />
                  <Button
                    type="submit"
                    disabled={busy || readOnly || !url.trim()}
                  >
                    导入
                  </Button>
                </form>
              )}
              <p className="text-xs leading-relaxed text-[#7C859B]">
                {readOnly
                  ? "当前目标已冻结，对话只读。"
                  : "可拖入或选择单个附件，最大 20 MiB。审阅目标卡片后，可发送“确认目标”或点击确认按钮。"}
              </p>
              {inputError && <ErrorNotice message={inputError} />}
              {action.isError && (
                <ErrorNotice
                  message={
                    action.error instanceof ApiRequestError &&
                    action.error.status === 409
                      ? `目标或任务状态已变化，已重新读取。请核对最新版本后再次确认。${action.error.message}`
                      : action.error.message
                  }
                />
              )}
            </div>
          }
        >
          <div
            ref={transcript}
            className="max-h-[60vh] space-y-4 overflow-y-auto pr-1"
          >
            {messages.isPending && taskId && <Skeleton />}
            {messages.isError && (
              <ErrorNotice
                message={messages.error.message}
                retry={() => void messages.refetch()}
              />
            )}
            {(!taskId || messages.data?.length === 0) && (
              <EmptyState title="描述你要复现的问题">
                可以先发送问题，也可以上传材料或导入公开讨论。内容会保存到当前任务，刷新后可继续。
              </EmptyState>
            )}
            {messages.data?.map((message) => (
              <article
                key={message.message_id}
                id={`message-${message.message_id}`}
                className={`break-words rounded-xl border p-4 ${message.role === "user" ? "ml-5 border-indigo-400/25 bg-indigo-500/10" : "mr-5 border-[#22293A] bg-[#151A26]"}`}
              >
                <div className="flex items-center gap-2 text-xs text-[#A1A9BC]">
                  {message.role === "user" ? (
                    <User className="h-3.5 w-3.5" />
                  ) : (
                    <Bot className="h-3.5 w-3.5" />
                  )}
                  {message.role === "user" ? "你" : "Research Agent"}
                  <time className="ml-auto" dateTime={message.created_at}>
                    {new Date(message.created_at).toLocaleTimeString()}
                  </time>
                </div>
                <p className="mt-2 whitespace-pre-wrap text-sm leading-relaxed text-[#D4DCEB]">
                  {message.text}
                </p>
                {message.source && (
                  <div className="mt-3 rounded-lg border border-[#30394D] p-2 text-xs text-[#9CA3B4]">
                    <span>
                      外部来源 · {message.source.platform} · 仅作为待核实材料
                    </span>
                    <p className="mt-1">{message.source.title}</p>
                    <a
                      className="break-all text-indigo-300 underline"
                      href={
                        /^https?:\/\//.test(message.source.url)
                          ? message.source.url
                          : undefined
                      }
                      target="_blank"
                      rel="noreferrer"
                    >
                      {message.source.url}
                    </a>
                  </div>
                )}
                {message.attachments.map((attachment) => (
                  <div
                    key={attachment.artifact_id}
                    className="mt-2 break-all rounded-lg bg-[#0E121A] p-2 text-xs text-[#A1A9BC]"
                  >
                    <Paperclip className="mr-1 inline h-3 w-3" />
                    {attachment.filename ?? attachment.artifact_id} ·{" "}
                    {attachment.size_bytes} 字节
                    <p className="mt-1 font-mono text-[10px]">
                      SHA-256 {attachment.sha256}
                    </p>
                  </div>
                ))}
              </article>
            ))}
          </div>
        </Panel>
        {taskId && (
          <Panel
            title="目标卡片"
            subtitle="确认前核对事实、来源与预算"
            accentBar
            icon={<Target className="h-4 w-4" />}
            headerRight={
              card && <VersionTag version={card.version} frozen={frozen} />
            }
            footer={
              <div className="space-y-3">
                <p className="text-xs text-[#8B94A8]">
                  手工编辑与保存草稿规划在 M2。当前请通过对话补充或更正事实。
                </p>
                <Button
                  className="w-full"
                  variant="primary"
                  disabled={!canConfirm || busy}
                  onClick={() => {
                    const review = reviewed();
                    if (review) action.mutate({ kind: "confirm", review });
                  }}
                >
                  确认目标并开始研究
                  <ArrowRight className="h-4 w-4" />
                </Button>
              </div>
            }
          >
            {goal.isPending && taskId && <Skeleton />}
            {goal.isError && (
              <ErrorNotice
                message={goal.error.message}
                retry={() => void goal.refetch()}
              />
            )}
            {taskId && !goal.isPending && !goal.isError && !card && (
              <EmptyState title="等待生成目标卡片">
                补充实际现象与预期结果，Agent 将整理目标并标注事实等级。
              </EmptyState>
            )}
            {!taskId && <EmptyState title="等待生成目标卡片" />}
            {card && (
              <div className="space-y-3">
                <GoalFact title="目标" fact={card.goal} />
                <GoalFact title="问题现象" fact={card.observed_behavior} />
                <GoalFact title="预期行为" fact={card.expected_behavior} />
                {card.environment.map((fact, index) => (
                  <GoalFact
                    key={`env-${index}`}
                    title={fact.name}
                    fact={fact}
                  />
                ))}
                {card.reproduction_steps.map((fact, index) => (
                  <GoalFact
                    key={`step-${index}`}
                    title={`复现步骤 ${index + 1}`}
                    fact={fact}
                  />
                ))}
                {card.acceptance_criteria.map((fact, index) => (
                  <GoalFact
                    key={`accept-${index}`}
                    title={`验收条件 ${index + 1}`}
                    fact={fact}
                  />
                ))}
                {card.constraints.map((fact, index) => (
                  <GoalFact
                    key={`constraint-${index}`}
                    title={`约束 ${index + 1}`}
                    fact={fact}
                  />
                ))}
                <div className="rounded-lg border border-[#252D40] bg-[#151A25] p-3 text-xs text-[#A1A9BC]">
                  <h3 className="mb-2 font-semibold text-[#E5E7EB]">
                    研究模式与预算
                  </h3>
                  <p>
                    {card.research_mode === "auto_discover"
                      ? "自动研究"
                      : "验证指定方案"}
                    {card.specified_solution && ` · ${card.specified_solution}`}
                  </p>
                  <dl className="mt-2 grid grid-cols-2 gap-2">
                    <dt>搜索轮次</dt>
                    <dd>{card.budget.max_search_rounds}</dd>
                    <dt>迭代次数</dt>
                    <dd>{card.budget.max_iterations}</dd>
                    <dt>Token 上限</dt>
                    <dd>{card.budget.max_tokens.toLocaleString()}</dd>
                    <dt>执行时长</dt>
                    <dd>{card.budget.max_execution_ms / 1000} 秒</dd>
                    <dt>沙箱 TTL</dt>
                    <dd>{card.budget.sandbox_ttl_ms / 1000} 秒</dd>
                    <dt>费用上限</dt>
                    <dd>
                      {card.budget.max_cost_usd_micros == null
                        ? "未设置"
                        : `$${card.budget.max_cost_usd_micros / 1000000}`}
                    </dd>
                  </dl>
                </div>
              </div>
            )}
          </Panel>
        )}
      </div>
    </div>
  );
}

function GoalFact({
  title,
  fact,
}: {
  title: string;
  fact: Schema["GoalFact"];
}) {
  return (
    <div className="rounded-lg border border-[#202737] bg-[#151A25] p-3">
      <div className="mb-2 flex items-center justify-between gap-2">
        <h3 className="text-xs font-semibold text-[#E5E7EB]">{title}</h3>
        <FactLevelTag level={fact.level} />
      </div>
      <p className="whitespace-pre-wrap break-words text-sm text-[#D4DCEB]">
        {fact.value ?? "待澄清"}
      </p>
      {fact.source_refs.length > 0 && (
        <p className="mt-2 break-all text-[10px] text-[#7C859B]">
          来源：{fact.source_refs.join("、")}
        </p>
      )}
    </div>
  );
}
