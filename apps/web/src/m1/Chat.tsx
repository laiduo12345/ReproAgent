import { useRef, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { useOutletContext } from "react-router-dom";
import { api, isMock, ApiRequestError } from "../api/client";
import { goalReference, type Schema } from "../api/contracts";
import { preview, type GoalEdit } from "../api/preview";
import {
  Button,
  EmptyState,
  ErrorNotice,
  FactLevelTag,
  Panel,
  Skeleton,
  VersionTag,
} from "../components";
import {
  Budget,
  Field,
  Notice,
  fieldClass,
  useRefresh,
  useTextDraft,
} from "./shared";

function GoalEditor({
  task,
  goal,
}: {
  task: Schema["TaskDetail"];
  goal: Schema["GoalCardVersion"];
}) {
  const refresh = useRefresh(task.id);
  const frozen = task.goal_version?.content_hash === goal.content_hash;
  const key = `m1-goal:${task.id}:${goal.content_hash}`;
  const [draftText, storeDraft] = useTextDraft(key);
  const initial: GoalEdit = {
    goal: goal.goal,
    observed_behavior: goal.observed_behavior,
    expected_behavior: goal.expected_behavior,
    acceptance_criteria: goal.acceptance_criteria,
    environment: goal.environment,
    budget: goal.budget,
    research_mode: goal.research_mode,
    specified_solution: goal.specified_solution,
  };
  const [edit, setEdit] = useState<GoalEdit>(() =>
    draftText ? JSON.parse(draftText) : structuredClone(initial),
  );
  const dirty = JSON.stringify(edit) !== JSON.stringify(initial);
  const change = (next: GoalEdit) => {
    setEdit(next);
    storeDraft(
      JSON.stringify(next) === JSON.stringify(initial)
        ? ""
        : JSON.stringify(next),
    );
  };
  const save = useMutation({
    mutationFn: () =>
      isMock
        ? preview.saveGoal(task.id, edit, task.revision)
        : api.updateGoal(task.id, {
            expected_revision: task.revision,
            goal: edit.goal.value,
            observed_behavior: edit.observed_behavior.value,
            expected_behavior: edit.expected_behavior.value,
          }),
    onSuccess: async () => {
      sessionStorage.removeItem(key);
      await refresh(undefined, false);
    },
    onError: () => refresh(undefined, false),
  });
  const confirm = useMutation({
    mutationFn: () =>
      api.confirmGoal(task.id, {
        reviewed: goalReference(goal),
        expected_revision: task.revision,
      }),
    onSuccess: (result) => refresh(result.task),
    onError: () => refresh(undefined, false),
  });
  const canEdit =
    !frozen &&
    (task.status === "CREATED" || task.waiting_reason === "confirm_goal");
  return (
    <Panel
      title="目标卡片"
      headerRight={<VersionTag version={goal.version} frozen={frozen} />}
    >
      <form
        className="space-y-4"
        onSubmit={(event) => {
          event.preventDefault();
          save.mutate();
        }}
      >
        {(["goal", "observed_behavior", "expected_behavior"] as const).map(
          (name, index) => (
            <div key={name} className="space-y-2">
              <Field label={["复现目标", "问题现象", "预期行为"][index]}>
                <textarea
                  className={fieldClass}
                  required
                  rows={3}
                  maxLength={50000}
                  disabled={!canEdit}
                  value={edit[name].value ?? ""}
                  onChange={(event) =>
                    change({
                      ...edit,
                      [name]: { ...edit[name], value: event.target.value },
                    })
                  }
                />
              </Field>
              <FactLevelTag level={edit[name].level} />
              <p className="break-all text-xs text-ink-muted">
                出处：{edit[name].source_refs.join("、") || "尚无来源"}
              </p>
            </div>
          ),
        )}
        <Field label="验收标准（每行一条）">
          <textarea
            className={fieldClass}
            required
            disabled={!canEdit || !isMock}
            value={edit.acceptance_criteria.map((f) => f.value).join("\n")}
            onChange={(event) =>
              change({
                ...edit,
                acceptance_criteria: event.target.value
                  .split("\n")
                  .map((value) => ({
                    value,
                    level: "confirmed",
                    source_refs: ["user-editor"],
                  })),
              })
            }
          />
        </Field>
        {edit.acceptance_criteria.map((fact, index) => (
          <p key={index} className="text-xs text-ink-secondary">
            <FactLevelTag level={fact.level} /> 出处：
            {fact.source_refs.join("、") || "待补充"}
          </p>
        ))}
        {(
          [
            ["复现步骤", goal.reproduction_steps],
            ["约束", goal.constraints],
          ] as const
        ).map(([label, facts]) => (
          <section key={label} className="space-y-2 text-xs">
            <h3 className="font-semibold">{label}</h3>
            {facts.length ? (
              facts.map((fact, index) => (
                <div key={index}>
                  <p>{fact.value ?? "待补充"}</p>
                  <FactLevelTag level={fact.level} />
                  <p className="break-all text-ink-muted">
                    出处：{fact.source_refs.join("、") || "待补充"}
                  </p>
                </div>
              ))
            ) : (
              <p className="text-ink-muted">尚无额外说明</p>
            )}
          </section>
        ))}
        {edit.environment.map((fact, index) => (
          <Field
            key={fact.name}
            label={`${fact.name}（出处：${fact.source_refs.join("、") || "待补充"}）`}
          >
            <input
              className={fieldClass}
              disabled={!canEdit || !isMock}
              value={fact.value ?? ""}
              onChange={(event) =>
                change({
                  ...edit,
                  environment: edit.environment.map((entry, i) =>
                    i === index
                      ? {
                          ...entry,
                          value: event.target.value || null,
                          level: event.target.value ? "confirmed" : "unknown",
                          source_refs: event.target.value
                            ? ["user-editor"]
                            : [],
                        }
                      : entry,
                  ),
                })
              }
            />
          </Field>
        ))}
        <Field label="研究模式">
          <select
            className={fieldClass}
            value={edit.research_mode}
            disabled={!canEdit || !isMock}
            onChange={(event) =>
              change({
                ...edit,
                research_mode: event.target.value as GoalEdit["research_mode"],
                specified_solution:
                  event.target.value === "specified" ? "" : null,
              })
            }
          >
            <option value="auto_discover">多方案自动探索</option>
            <option value="specified">指定方案验证</option>
          </select>
        </Field>
        {edit.research_mode === "specified" && (
          <Field label="指定方案核心方法">
            <textarea
              className={fieldClass}
              required
              disabled={!canEdit || !isMock}
              value={edit.specified_solution ?? ""}
              onChange={(event) =>
                change({ ...edit, specified_solution: event.target.value })
              }
            />
          </Field>
        )}
        <h3 className="text-sm font-semibold">预算与保留时间</h3>
        <Budget
          value={edit.budget}
          disabled={!canEdit || !isMock}
          onChange={(budget) => change({ ...edit, budget })}
        />
        {dirty && (
          <Notice>
            有未保存修改。保存生成新版本后，须重新审阅该版本才可确认。
          </Notice>
        )}
        {!isMock && (
          <Notice>
            目标、实际现象与预期可保存到服务端；环境、验收标准、预算和研究模式的更新契约尚待补齐。
          </Notice>
        )}
        <div className="flex flex-wrap gap-2">
          <Button type="submit" disabled={!canEdit || !dirty || save.isPending}>
            {save.isPending ? "保存中…" : "保存草稿"}
          </Button>
          <Button
            variant="primary"
            disabled={
              !canEdit ||
              task.waiting_reason !== "confirm_goal" ||
              dirty ||
              save.isPending ||
              confirm.isPending
            }
            onClick={() => confirm.mutate()}
          >
            确认目标并开始研究
          </Button>
        </div>
        {frozen && <Notice>此目标版本已冻结，无法继续编辑。</Notice>}
        {save.isError && <ErrorNotice message={save.error.message} />}
        {confirm.isError && <ErrorNotice message={confirm.error.message} />}
      </form>
    </Panel>
  );
}
export function M1Chat() {
  const task = useOutletContext<Schema["TaskDetail"]>(),
    refresh = useRefresh(task.id);
  const [text, setText] = useTextDraft(`m1-message:${task.id}`),
    [url, setUrl] = useState(""),
    [fileError, setFileError] = useState("");
  const fileInput = useRef<HTMLInputElement>(null);
  const attachmentDownload = useMutation({
    mutationFn: (artifactId: string) =>
      api.downloadArtifact(task.id, artifactId),
  });
  const messages = useQuery({
    queryKey: ["messages", task.id],
    queryFn: () => api.messages(task.id),
  });
  const goal = useQuery({
    queryKey: ["goal", task.id],
    queryFn: async () => {
      try {
        return await api.goal(task.id);
      } catch (error) {
        if (error instanceof ApiRequestError && error.status === 404)
          return null;
        throw error;
      }
    },
    retry: false,
  });
  const send = useMutation({
    mutationFn: () => {
      const explicit = /^确认目标(?:\s+v(\d+))?$/.exec(text.trim());
      if (explicit && goal.data && task.waiting_reason === "confirm_goal") {
        if (
          sessionStorage.getItem(`m1-goal:${task.id}:${goal.data.content_hash}`)
        )
          throw new Error("请先保存右侧目标修改，再审阅新版本并确认。");
        if (explicit[1] && Number(explicit[1]) !== goal.data.version)
          throw new Error("目标版本已变化，请审阅当前版本后确认。");
        return api.addMessage(task.id, {
          text: "确认目标",
          reviewed_goal: {
            reviewed: goalReference(goal.data),
            expected_revision: task.revision,
          },
        });
      }
      return api.addMessage(task.id, { text: text.trim() });
    },
    onSuccess: async () => {
      setText("");
      const latest = await api.task(task.id);
      await refresh(
        latest,
        latest.status !== task.status ||
          latest.waiting_reason !== task.waiting_reason,
      );
    },
    onError: () => refresh(undefined, false),
  });
  const upload = useMutation({
    mutationFn: async (file: File) => {
      if (!isMock) {
        if (file.size > 20 * 1024 * 1024)
          throw new Error("附件上限为 20 MiB。");
        return api.attach(task.id, file);
      }
      if (file.size > 1_048_576)
        throw new Error(
          "演示附件上限为 1 MiB，请选取较小的文本、CSV、日志或配置文件。",
        );
      if (!/\.(txt|csv|log|json|yaml|yml|toml|ini|cfg|py)$/i.test(file.name))
        throw new Error(
          "演示支持 txt、csv、log、json、yaml、toml、ini、cfg、py 文本附件。",
        );
      return preview.attach(task.id, {
        name: file.name,
        size: file.size,
        text: await file.text(),
      });
    },
    onSuccess: () => refresh(undefined, false),
  });
  const importLink = useMutation({
    mutationFn: () => {
      const parsed = new URL(url);
      if (
        !["http:", "https:"].includes(parsed.protocol) ||
        parsed.username ||
        parsed.password
      )
        throw new Error("请输入不含账号密码的 HTTP(S) 公开链接。");
      return isMock
        ? preview.importUrl(task.id, parsed.href)
        : api.importUrl(task.id, parsed.href);
    },
    onSuccess: () => {
      setUrl("");
      return refresh(undefined, false);
    },
  });
  const pickFiles = (files: FileList | null) => {
    setFileError("");
    if (!files?.length) return;
    if (files.length > 1) {
      setFileError("请逐个提交附件。");
      return;
    }
    upload.mutate(files[0]);
  };
  return (
    <div className="grid min-w-0 gap-5 lg:grid-cols-2">
      <Panel
        title="问题澄清"
        subtitle={isMock ? "本地演示对话，刷新后可恢复" : "Research Agent 对话"}
      >
        <div
          className="space-y-4"
          onDragOver={(event) => {
            event.preventDefault();
          }}
          onDrop={(event) => {
            event.preventDefault();
            if (!upload.isPending) pickFiles(event.dataTransfer.files);
          }}
        >
          {messages.isPending && <Skeleton />}
          {messages.isError && (
            <ErrorNotice
              message={messages.error.message}
              retry={() => void messages.refetch()}
            />
          )}
          {!messages.data?.length && messages.isSuccess && (
            <EmptyState title="描述你的故障，开始澄清目标" />
          )}
          {messages.data?.map((message) => (
            <article
              key={message.message_id}
              id={message.message_id}
              className={`rounded-lg border p-3 ${message.role === "user" ? "border-indigo-400/30 bg-indigo-500/10" : "border-border bg-elevated"}`}
            >
              <small className="text-ink-muted">
                {message.role === "user"
                  ? "你"
                  : isMock
                    ? "Research Agent · 样例回复"
                    : "Research Agent"}{" "}
                · {new Date(message.created_at).toLocaleString("zh-CN")}
              </small>
              {message.source && (
                <p className="mt-2 break-all text-xs text-ink-secondary">
                  来源：{message.source.platform} ·{" "}
                  {message.source.title ?? message.source.url} ·{" "}
                  {message.source.author ?? "作者未知"}
                </p>
              )}
              {message.attachments?.map((file) => (
                <Button
                  key={file.artifact_id}
                  size="sm"
                  className="mt-2 max-w-full whitespace-normal"
                  disabled={attachmentDownload.isPending}
                  onClick={() => attachmentDownload.mutate(file.artifact_id)}
                >
                  下载附件：{file.filename ?? file.artifact_id}（
                  {file.size_bytes} bytes）
                </Button>
              ))}
              <p className="mt-2 break-words whitespace-pre-wrap text-sm">
                {message.text}
              </p>
            </article>
          ))}
          {task.waiting_reason === "confirm_goal" && goal.data && (
            <Notice>
              审阅右侧目标后，也可发送“确认目标 v{goal.data.version}
              ”完成同一版本确认。保存未提交的修改后再确认。
            </Notice>
          )}
          <form
            className="space-y-2"
            onSubmit={(event) => {
              event.preventDefault();
              if (text.trim()) send.mutate();
            }}
          >
            <Field label="补充问题">
              <textarea
                className={fieldClass}
                rows={4}
                maxLength={50000}
                required
                value={text}
                onChange={(event) => setText(event.target.value)}
                disabled={send.isPending}
              />
            </Field>
            <Button
              variant="primary"
              type="submit"
              disabled={!text.trim() || send.isPending}
            >
              {send.isPending ? "发送中…" : "发送"}
            </Button>
          </form>
          <input
            ref={fileInput}
            type="file"
            className="sr-only"
            aria-label="样本或日志附件"
            accept={
              isMock
                ? ".txt,.csv,.log,.json,.yaml,.yml,.toml,.ini,.cfg,.py"
                : undefined
            }
            disabled={upload.isPending}
            onChange={(event) => {
              pickFiles(event.target.files);
              event.target.value = "";
            }}
          />
          <Button
            disabled={upload.isPending}
            onClick={() => fileInput.current?.click()}
          >
            {upload.isPending ? "正在提交附件…" : "添加附件（也可拖入）"}
          </Button>
          <form
            className="flex flex-wrap items-end gap-2"
            onSubmit={(event) => {
              event.preventDefault();
              importLink.mutate();
            }}
          >
            <Field label="公开问题链接">
              <input
                className={fieldClass}
                type="url"
                required
                value={url}
                onChange={(event) => setUrl(event.target.value)}
                disabled={importLink.isPending}
              />
            </Field>
            <Button type="submit" disabled={!url || importLink.isPending}>
              导入链接
            </Button>
          </form>
          {isMock ? (
            <p className="text-xs text-ink-muted">
              附件与链接仅保存到本机演示数据，不读取远端网页；文本附件上限 1
              MiB。
            </p>
          ) : (
            <Notice>
              附件每份最多 20 MiB；公开链接支持 GitHub Issue／评论和 Stack
              Overflow 问题／回答。导入的正文按不可信纯文本展示。
            </Notice>
          )}
          {[send, upload, importLink, attachmentDownload].map(
            (mutation, i) =>
              mutation.isError && (
                <ErrorNotice key={i} message={mutation.error.message} />
              ),
          )}
          {fileError && <ErrorNotice message={fileError} />}
        </div>
      </Panel>
      <div>
        {goal.isPending ? (
          <Skeleton />
        ) : goal.isError ? (
          <ErrorNotice
            message={goal.error.message}
            retry={() => void goal.refetch()}
          />
        ) : goal.data ? (
          <GoalEditor
            key={`${task.id}:${goal.data.content_hash}`}
            task={task}
            goal={goal.data}
          />
        ) : (
          <EmptyState title="等待生成目标卡片">
            请提供目标、实际现象与预期结果。
          </EmptyState>
        )}
      </div>
    </div>
  );
}
