import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import {
  keepPreviousData,
  useInfiniteQuery,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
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
  mergeEvents,
  type Schema,
  type TaskEvent,
  type TaskStatus,
  type Verdict,
} from "./api/contracts";
import { demoActions, isDemoFlow, type DemoAction } from "./api/demo";
import {
  CodeDiffViewer,
  EmptyState,
  ErrorNotice,
  FactLevelTag,
  Skeleton,
  StatusBadge,
  TerminalLogViewer,
  VersionTag,
  statusLabels,
  verdictLabels,
} from "./components";
import { useWorkspace } from "./store";

function Panel({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="panel">
      <h2>{title}</h2>
      {children}
    </section>
  );
}
function PageTitle({
  eyebrow,
  title,
  children,
}: {
  eyebrow: string;
  title: string;
  children: ReactNode;
}) {
  return (
    <header className="page-title">
      <div>
        <p className="eyebrow">{eyebrow}</p>
        <h1>{title}</h1>
        <p>{children}</p>
      </div>
    </header>
  );
}
function Shell() {
  const health = useQuery({
    queryKey: ["health"],
    queryFn: api.health,
    retry: false,
    refetchInterval: 30000,
  });
  const location = useLocation(),
    heading = useRef<HTMLElement>(null);
  useEffect(() => {
    heading.current?.focus();
  }, [location.pathname]);
  return (
    <div className="workspace">
      <a href="#main" className="skip">
        跳转到主要内容
      </a>
      <aside className="sidebar">
        <Link className="brand" to="/tasks">
          <span className="brand-mark">R</span> ReproAgent
        </Link>
        <p className="sidebar-caption">复现 · 研究 · 验证</p>
        <nav aria-label="主导航">
          <NavLink to="/tasks">▤　任务工作台</NavLink>
          <NavLink to="/settings">⚙　资源与模型</NavLink>
        </nav>
        <div className="sidebar-footer">
          <strong>本地优先的实验工作台</strong>
          <p>用证据推进每一次修复。</p>
          <span className="badge neutral">M0 · 前端基础</span>
        </div>
      </aside>
      <div className="body">
        <header className="topbar">
          <span>工作空间 / ReproAgent</span>
          <span role="status" className="connection">
            {isMock
              ? "● Mock 演示"
              : health.isPending
                ? "检查 API 连接…"
                : health.isSuccess && health.data.status === "ok"
                  ? "● API 已连接"
                  : "○ API 不可达"}
          </span>
        </header>
        <main id="main" ref={heading} tabIndex={-1}>
          {isMock && (
            <div className="notice">
              演示模式：任务、确认结果、执行日志和下载均由本地样例提供。
            </div>
          )}
          <Outlet />
        </main>
        <footer>ReproAgent · 可追溯的目标，可验证的结果</footer>
      </div>
    </div>
  );
}
function ContractPending() {
  return (
    <EmptyState title="业务接口待接入">
      运行 npm run dev:mock 可浏览完整的 M0 样例。
    </EmptyState>
  );
}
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
function Dashboard() {
  const { search, status, setSearch, setStatus } = useWorkspace();
  const navigate = useNavigate();
  const client = useQueryClient();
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
  const create = useMutation({
    mutationFn: () => api.createTask({}),
    onSuccess: (task) => {
      void client.invalidateQueries({ queryKey: ["tasks"] });
      void client.invalidateQueries({ queryKey: ["dashboard"] });
      navigate(taskPath(task));
    },
  });
  return (
    <>
      <PageTitle eyebrow="OVERVIEW / UI-01" title="任务工作台">
        从问题到证据，掌握每一项实验的进展。
      </PageTitle>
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
          {summary.isError ? (
            <ErrorNotice message={summary.error.message} retry={() => void summary.refetch()} />
          ) : summary.data && <div className="metrics">
            {[
              ["待确认", summary.data.waiting_confirmation, "等待审阅目标或方案"],
              ["执行中", summary.data.executing, "进行中的运行"],
              ["排队中", summary.data.queued, "等待执行的任务"],
              ["沙箱占用", `${summary.data.sandbox_usage.used} / ${summary.data.sandbox_usage.capacity}`, "本地样例配额"],
            ].map(([label, count, note]) => (
              <div className="metric" key={label}>
                <span>{label}</span>
                <strong>{count}</strong>
                <small>{note}</small>
              </div>
            ))}
          </div>}
          <Panel title="近期任务">
            <div className="toolbar">
              <label className="field grow">
                搜索任务
                <input
                  placeholder="搜索任务名称或编号"
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                />
              </label>
              <label className="field">
                任务状态
                <select
                  value={status}
                  onChange={(e) => setStatus(e.target.value as TaskStatus | "")}
                >
                  <option value="">全部状态</option>
                  {(Object.keys(statusLabels) as TaskStatus[]).map((value) => (
                    <option key={value} value={value}>
                      {statusLabels[value]}
                    </option>
                  ))}
                </select>
              </label>
              <button disabled={create.isPending} onClick={() => create.mutate()}>
                新建演示任务
              </button>
            </div>
            {create.isError && <ErrorNotice message={create.error.message} />}
            {query.data.length ? (
              <div className="table-scroll">
                <table>
                  <thead>
                    <tr>
                      <th>任务</th>
                      <th>状态</th>
                      <th>更新时间</th>
                      <th>操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {query.data.map((task) => (
                      <tr key={task.id}>
                        <td>
                          <Link className="task-title" to={taskPath(task)}>
                            {task.title}
                          </Link>
                          <small>
                            {task.id}
                            {task.waiting_reason
                              ? ` / ${task.waiting_reason}`
                              : ""}
                          </small>
                        </td>
                        <td>
                          <StatusBadge status={task.status} />
                        </td>
                        <td>
                          {new Date(task.updated_at).toLocaleString("zh-CN")}
                        </td>
                        <td>
                          <Link to={taskPath(task)}>查看 →</Link>
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : (
              <EmptyState title="没有匹配的任务">
                <button
                  onClick={() => {
                    setSearch("");
                    setStatus("");
                  }}
                >
                  清除筛选
                </button>
              </EmptyState>
            )}
          </Panel>
        </>
      )}
    </>
  );
}
function useTaskUpdate(id: string) {
  const client = useQueryClient();
  const navigate = useNavigate();
  const location = useLocation();
  return {
    onSuccess: (task: Schema["TaskDetail"]) => {
      client.setQueryData(["task", id], task);
      void client.invalidateQueries({ queryKey: ["tasks"] });
      void client.invalidateQueries({ queryKey: ["dashboard"] });
      void client.invalidateQueries({ queryKey: ["messages", id] });
      void client.invalidateQueries({ queryKey: ["progress", id] });
      void client.invalidateQueries({ queryKey: ["events", id] });
      const destination = taskPath(task);
      if (destination !== location.pathname) navigate(destination);
    },
    onError: () => {
      void client.invalidateQueries({ queryKey: ["task", id] });
      void client.invalidateQueries({ queryKey: ["goal", id] });
      void client.invalidateQueries({ queryKey: ["plan", id] });
    },
  };
}

const actionsByStatus: Partial<Record<TaskStatus, DemoAction[]>> = {
  CREATED: ["prepare_goal"],
  RESEARCHING: ["prepare_plan"],
  EXECUTING: ["pause", "complete"],
  PAUSED: ["resume"],
};

function DemoFlowControls({ task }: { task: Schema["TaskDetail"] }) {
  const update = useTaskUpdate(task.id);
  const advance = useMutation({
    mutationFn: (action: DemoAction) => api.advanceDemo(task.id, action, task.revision),
    ...update,
  });
  const actions = isDemoFlow(task.id) ? actionsByStatus[task.status] ?? [] : [];
  if (!actions.length && !advance.isError) return null;
  return (
    <div className="notice badge-list">
      {actions.map((action) => (
        <button key={action} disabled={advance.isPending} onClick={() => advance.mutate(action)}>
          演示：{demoActions[action]}
        </button>
      ))}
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
  if (query.isError)
    return (
      <ErrorNotice
        message={query.error.message}
        retry={() => void query.refetch()}
      />
    );
  return (
    <>
      <div className="task-heading">
        <div>
          <Link to="/tasks">← 全部任务</Link>
          <h1>{query.data.title}</h1>
        </div>
        <StatusBadge status={query.data.status} />
      </div>
      {query.data.waiting_reason && (
        <p className="notice">
          等待用户：{query.data.waiting_reason}（示例状态）
        </p>
      )}
      <DemoFlowControls key={`demo:${id}`} task={query.data} />
      <nav className="tabs" aria-label="任务阶段">
        {[
          ["chat", "01 目标对话"],
          ["research", "02 研究方案"],
          ["execution", "03 执行监控"],
          ["report", "04 验证报告"],
        ].map(([path, label]) => (
          <NavLink key={path} to={`/tasks/${encodeURIComponent(id)}/${path}`}>
            {label}
          </NavLink>
        ))}
      </nav>
      <Outlet key={`stage:${id}`} context={query.data} />
    </>
  );
}
function Chat() {
  const task = useOutletContext<Schema["TaskDetail"]>();
  const { id } = task;
  const client = useQueryClient();
  const update = useTaskUpdate(id);
  const [text, setText] = useState("");
  const messages = useQuery({ queryKey: ["messages", id], queryFn: () => api.messages(id) });
  const hasGoal = task.status !== "CREATED";
  const goal = useQuery({
    queryKey: ["goal", id],
    queryFn: () => api.goal(id),
    enabled: hasGoal,
  });
  const send = useMutation({
    mutationFn: (message: string) => api.addMessage(id, { text: message }),
    onSuccess: () => {
      setText("");
      void client.invalidateQueries({ queryKey: ["messages", id] });
      void client.invalidateQueries({ queryKey: ["events", id] });
    },
  });
  const confirm = useMutation({
    mutationFn: (body: Schema["ConfirmationRequest"]) => api.confirmGoal(id, body),
    onSuccess: ({ task }) => update.onSuccess(task),
    onError: update.onError,
  });
  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (text.trim()) send.mutate(text.trim());
  }

  return (
    <div className="columns">
      <Panel title="目标对话">
        {messages.isPending && <Skeleton />}
        {messages.isError && <ErrorNotice message={messages.error.message} retry={() => void messages.refetch()} />}
        {messages.data?.map((message) => (
          <div key={message.message_id} className={message.role === "user" ? "message user-message" : "message"}>
            <small>{message.role === "user" ? "你" : "Research Agent · 样例回复"}</small>
            <p>{message.text}</p>
          </div>
        ))}
        <form onSubmit={submit}>
          <label className="field">
            补充问题
            <textarea value={text} onChange={(event) => setText(event.target.value)} disabled={send.isPending} rows={4} />
          </label>
          <button disabled={send.isPending || !text.trim()}>发送</button>
        </form>
        {send.isError && <ErrorNotice message={send.error.message} />}
      </Panel>
      <Panel title="目标卡片">
        {!hasGoal ? <EmptyState title="等待生成目标卡片" /> : goal.isPending ? (
          <Skeleton />
        ) : goal.isError ? (
          <ErrorNotice message={goal.error.message} retry={() => void goal.refetch()} />
        ) : (
          <GoalPreview goal={goal.data} task={task} onConfirm={confirm.mutate} pending={confirm.isPending} />
        )}
        {confirm.isError && <ErrorNotice message={confirm.error.message} />}
      </Panel>
    </div>
  );
}
function GoalPreview({ goal, task, onConfirm, pending }: {
  goal: Schema["GoalCardVersion"];
  task: Schema["TaskDetail"];
  onConfirm: (body: Schema["ConfirmationRequest"]) => void;
  pending: boolean;
}) {
  const facts = [
    { ...goal.observed_behavior, name: "问题现象" },
    { ...goal.expected_behavior, name: "预期行为" },
    ...goal.environment,
  ];
  return (
    <>
      <VersionTag version={goal.version} frozen={task.goal_version?.content_hash === goal.content_hash} />
      <dl className="facts">
        {facts.map(({ name, level, value }) => (
          <div key={name}>
            <dt>{name} <FactLevelTag level={level} /></dt>
            <dd>{value ?? "待补充"}</dd>
          </div>
        ))}
      </dl>
      {isDemoFlow(task.id) && task.waiting_reason === "confirm_goal" && (
        <button disabled={pending} onClick={() => onConfirm({
          reviewed: { object_id: goal.goal_id, version: goal.version, content_hash: goal.content_hash },
          expected_revision: task.revision,
        })}>
          确认目标并开始研究
        </button>
      )}
    </>
  );
}
function Research() {
  const task = useOutletContext<Schema["TaskDetail"]>();
  const { id } = task;
  const update = useTaskUpdate(id);
  const hasPlan = task.waiting_reason === "confirm_package" || Boolean(task.latest_run_id);
  const query = useQuery({
    queryKey: ["plan", id],
    queryFn: () => api.plan(id),
    enabled: hasPlan,
  });
  const confirm = useMutation({
    mutationFn: (body: Schema["PlanConfirmationRequest"]) => api.confirmPlan(id, body),
    onSuccess: ({ task }) => update.onSuccess(task),
    onError: update.onError,
  });
  const [selection, setSelection] = useState<string | null>(null);
  if (!hasPlan) return <EmptyState title="等待生成候选方案" />;
  if (query.isPending) return <Skeleton />;
  if (query.isError) return <ErrorNotice message={query.error.message} retry={() => void query.refetch()} />;

  const plan = query.data;
  const selected = plan.candidates.some(({ candidate_id }) => candidate_id === selection)
    ? selection : plan.candidates[0]?.candidate_id;
  return (
    <div className="columns research">
      <Panel title="证据来源">
        {plan.source_evidence.map((evidence) => (
          <p key={evidence.evidence_id}>
            {evidence.excerpt}{" "}
            <a href={evidence.source_url} target="_blank" rel="noreferrer">查看文档</a>
          </p>
        ))}
      </Panel>
      <Panel title="候选方案">
        <VersionTag version={plan.reference.version} />
        {plan.candidates.map((candidate) => (
          <div className="message" key={candidate.candidate_id}>
            <label>
              <input type="radio" name="candidate" value={candidate.candidate_id}
                checked={selected === candidate.candidate_id}
                disabled={task.waiting_reason !== "confirm_package"}
                onChange={() => setSelection(candidate.candidate_id)} />
              {candidate.title}
            </label>
            <p>{candidate.steps.join(" ")}</p>
          </div>
        ))}
      </Panel>
      <Panel title="执行前审阅">
        <h3>验证判据</h3>
        <ul>{plan.verification_oracle.acceptance_assertions.map((assertion) => (
          <li key={assertion}>{assertion}</li>
        ))}</ul>
        <h3>环境与权限</h3>
        <p>{plan.environment_spec.base_image} · 可写 {plan.execution_scope.writable_paths.join("、")}</p>
        {isDemoFlow(id) && task.waiting_reason === "confirm_package" && selected && (
          <button disabled={confirm.isPending} onClick={() => confirm.mutate({
            reviewed: plan.reference,
            expected_revision: task.revision,
            selected_candidate_ids: [selected],
          })}>
            确认资料包并开始实验
          </button>
        )}
        {confirm.isError && <ErrorNotice message={confirm.error.message} />}
      </Panel>
    </div>
  );
}
function Execution() {
  const { id } = useOutletContext<Schema["TaskDetail"]>();
  const client = useQueryClient();
  const [live, setLive] = useState<TaskEvent[]>([]),
    [connection, setConnection] = useState("尚未开始"),
    [afterSeq, setAfterSeq] = useState<number | null>(null);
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
  return (
    <>
      <div className="stage-strip">
        {([
          ["environment_setup", "环境准备"],
          ["baseline_reproduction", "基线复现"],
          ["solution_execution", "方案执行"],
          ["independent_verification", "独立验证"],
        ] as const).map(([stage, label], i) => (
          <span key={stage} aria-current={progress.data?.stage === stage ? "step" : undefined}>
            <b>0{i + 1}</b> {label}
          </span>
        ))}
      </div>
      <p className="muted" role="status">事件流：{connection}</p>
      {progress.isError && <ErrorNotice message={progress.error.message} retry={() => void progress.refetch()} />}
      <div className="columns">
        <Panel title="终端输出">
          {history.isError && (
            <ErrorNotice
              message={history.error.message}
              retry={() => void history.refetch()}
            />
          )}
          <TerminalLogViewer
            lines={events.filter((event) => event.type === "log")
              .map((event) => `[${event.seq}] ${event.payload.message}`)}
          />
          {history.hasNextPage && (
            <button
              onClick={() => void history.fetchNextPage()}
              disabled={history.isFetchingNextPage}
            >
              加载下一页历史
            </button>
          )}
          {history.isSuccess && !history.hasNextPage && afterSeq === null && (
            <button
              onClick={() => {
                setConnection("连接中");
                setAfterSeq(historyEvents.at(-1)?.seq ?? 0);
              }}
            >
              播放实时日志演示
            </button>
          )}
        </Panel>
        <Panel title="工作区改动 · 示例">
          <CodeDiffViewer
            diff={
              '--- a/reproduce.py\n+++ b/reproduce.py\n@@ -1 +1 @@\n-return pd.read_csv(path)\n+return pd.read_csv(path, dtype={"id": "Int64"})'
            }
          />
          <p className="muted">CPU、内存、Worker 心跳和四维预算待接入。</p>
          <button disabled>取消 · 待接入</button>
        </Panel>
      </div>
    </>
  );
}
function Report() {
  const task = useOutletContext<Schema["TaskDetail"]>();
  const runId = task.latest_run_id;
  const query = useQuery({
    queryKey: ["report", task.id, runId],
    queryFn: () => api.report(task.id, runId!),
    enabled: task.status === "COMPLETED" && Boolean(runId),
  });
  const download = useMutation({
    mutationFn: (artifact?: string) => artifact
      ? api.downloadArtifact(task.id, artifact)
      : api.downloadPackage(task.id, runId!),
  });
  if (task.status === "COMPLETED" && runId && query.isPending) return <Skeleton />;
  if (query.isError) return <ErrorNotice message={query.error.message} retry={() => void query.refetch()} />;
  if (query.data) {
    const { verification, artifacts, reproduction_package } = query.data;
    const stages = [
      ["环境准备", verification.environment_setup],
      ["原始故障复现", verification.baseline_reproduction],
      ["独立验证", verification.fix_verification],
    ] as const;
    return (
      <div className="columns">
        <Panel title="验证结论">
          <StatusBadge status={verification.verdict} />
          <ol className="checks">
            {stages.map(([label, stage]) => (
              <li key={label}>
                {label} <span>{stage.status}</span>
                {stage.assertions.map((assertion) => (
                  <p key={assertion.assertion_id}>{assertion.observed}</p>
                ))}
              </li>
            ))}
          </ol>
        </Panel>
        <Panel title="适用范围与复现材料">
          {verification.conditions.map((condition) => <p key={condition}>{condition}</p>)}
          {verification.unverified_boundaries.map((boundary) => <p key={boundary}>{boundary}</p>)}
          <div className="badge-list">
            {artifacts.map((artifact) => (
              <button key={artifact.artifact_id} disabled={download.isPending}
                onClick={() => download.mutate(artifact.artifact_id)}>
                下载 {artifact.artifact_id}
              </button>
            ))}
            {reproduction_package && (
              <button disabled={download.isPending} onClick={() => download.mutate(undefined)}>
                下载复现包
              </button>
            )}
          </div>
          {download.isError && <ErrorNotice message={download.error.message} />}
        </Panel>
      </div>
    );
  }
  return (
    <>
      <Panel title="验证结论组件预览">
        <p>当前任务尚无报告。以下展示五种裁决样式。</p>
        <div className="badge-list">
          {(Object.keys(verdictLabels) as Verdict[]).map((verdict) => (
            <StatusBadge key={verdict} status={verdict} />
          ))}
        </div>
      </Panel>
    </>
  );
}
function Settings() {
  return (
    <>
      <PageTitle eyebrow="RESOURCES / UI-06" title="资源与模型">
        查看本地实验资源，管理双 Agent 接入。
      </PageTitle>
      <Panel title="本地沙箱">
        <EmptyState title="资源接口待接入">
          CPU、内存配额、租约及 TTL 将由服务端提供。
        </EmptyState>
      </Panel>
      <div className="columns">
        {["Research Agent", "Execution Agent"].map((agent) => (
          <Panel key={agent} title={agent}>
            <label className="field">
              模型提供方
              <input disabled placeholder="模型配置将在 M2 接入" />
            </label>
            <label className="field">
              API Key
              <input
                disabled
                type="password"
                placeholder="凭据由宿主机控制平面保存"
                autoComplete="off"
              />
            </label>
            <button disabled>测试连接 · 待接入</button>
          </Panel>
        ))}
      </div>
    </>
  );
}
export function App() {
  return (
    <Routes>
      <Route element={<Shell />}>
        <Route index element={<Navigate to="/tasks" replace />} />
        <Route path="tasks" element={<Dashboard />} />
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
              <Link to="/tasks">返回任务工作台</Link>
            </EmptyState>
          }
        />
      </Route>
    </Routes>
  );
}
