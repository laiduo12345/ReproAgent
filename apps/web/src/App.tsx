import { useEffect, useRef, useState, type ReactNode } from "react";
import {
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
              演示模式：数据为本地样例，确认、执行和下载将在后续阶段接入。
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
      当前真实 API 仅提供健康检查。运行 npm run dev:mock 可浏览 M0 示例。
    </EmptyState>
  );
}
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
function Dashboard() {
  const query = useQuery({
    queryKey: ["tasks"],
    queryFn: api.tasks,
    enabled: isMock,
  });
  const { search, status, setSearch, setStatus } = useWorkspace();
  const keyword = search.trim().toLowerCase();
  const tasks = query.data ?? [],
    filtered = tasks.filter(
      (task) =>
        (task.title.toLowerCase().includes(keyword) ||
          task.id.toLowerCase().includes(keyword)) &&
        (!status || task.status === status),
    );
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
          <div className="metrics">
            {[
              [
                "待确认",
                tasks.filter(
                  (task) =>
                    task.waiting_reason === "confirm_goal" ||
                    task.waiting_reason === "confirm_package",
                ).length,
                "需要你的决策",
              ],
              [
                "执行中",
                tasks.filter((t) => t.status === "EXECUTING").length,
                "独立实验进行中",
              ],
              ["排队中", "—", "等待 Run 契约"],
              ["沙箱占用", "—", "等待资源契约"],
            ].map(([label, count, note]) => (
              <div className="metric" key={label}>
                <span>{label}</span>
                <strong>{count}</strong>
                <small>{note}</small>
              </div>
            ))}
          </div>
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
                  {taskStatuses.map((value) => (
                    <option key={value} value={value}>
                      {statusLabels[value]}
                    </option>
                  ))}
                </select>
              </label>
              <button disabled title="M1 接入任务创建">
                新建任务 · 待接入
              </button>
            </div>
            {filtered.length ? (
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
                    {filtered.map((task) => (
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
function DemoFlowControls({ task }: { task: DemoTaskDetail }) {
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
    <div className="notice">
      {task.demo_next_action && (
        <button disabled={advance.isPending} onClick={() => advance.mutate()}>
          演示：{task.demo_next_action}
        </button>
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
          <NavLink key={path} to={`/tasks/${id}/${path}`}>
            {label}
          </NavLink>
        ))}
      </nav>
      <Outlet key={`stage:${id}`} />
    </>
  );
}
function Chat() {
  return (
    <div className="columns">
      <Panel title="目标对话">
        <div className="message user-message">
          <small>你 · 示例输入</small>
          <p>CSV 列包含空值，转换为整数时失败，希望保留空值并正常读取。</p>
        </div>
        <div className="message">
          <small>Research Agent · 示例回复</small>
          <p>请补充 pandas 版本、最小 CSV 样本及完整堆栈，以便明确复现边界。</p>
        </div>
        <label className="field">
          补充问题
          <textarea disabled placeholder="对话发送将在 M1 接入" rows={5} />
        </label>
        <button disabled>发送 · 待接入</button>
      </Panel>
      <Panel title="目标卡片">
        <VersionTag version={1} />
        <dl className="facts">
          <dt>
            问题现象 <FactLevelTag level="confirmed" />
          </dt>
          <dd>
            含空值的 CSV 列无法直接转换为 int。<small>来源：用户示例输入</small>
          </dd>
          <dt>
            预期行为 <FactLevelTag level="confirmed" />
          </dt>
          <dd>
            保留缺失值，得到可空整数列。<small>来源：用户示例输入</small>
          </dd>
          <dt>
            环境 <FactLevelTag level="inferred" />
          </dt>
          <dd>
            Python / pandas<small>依据：问题上下文，尚待版本信息</small>
          </dd>
          <dt>
            版本与样本 <FactLevelTag level="unknown" />
          </dt>
          <dd>待补充</dd>
        </dl>
        <p className="muted">
          四维预算：搜索轮次、迭代次数、执行时限、Token / 费用将在 M1 审阅。
        </p>
        <button disabled>确认目标并开始研究 · 待接入</button>
      </Panel>
    </div>
  );
}
function Research() {
  return (
    <div className="columns research">
      <Panel title="证据来源">
        <EmptyState title="尚未执行真实检索">
          外部出处、原文摘录与 Agent 推导依据会分别呈现。
        </EmptyState>
      </Panel>
      <Panel title="候选方案 · 示例">
        <VersionTag version={1} />
        <h3>使用 pandas nullable Int64</h3>
        <p>将包含缺失值的列转为可空整数类型。</p>
        <span className="badge info">Agent 推导示例</span>
        <p className="muted">并非已研究或已验证的修复建议。</p>
      </Panel>
      <Panel title="执行前审阅">
        <h3>冻结验证判据</h3>
        <p>保留缺失值，非空值转换后相等。</p>
        <h3>环境与权限</h3>
        <p>待后端提供镜像、写入边界、网络策略及预算。</p>
        <button disabled>确认资料包并开始实验 · 待接入</button>
      </Panel>
    </div>
  );
}
function Execution() {
  const { id = "" } = useParams();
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
  return (
    <>
      <div className="stage-strip">
        {["环境准备", "基线复现", "方案执行", "独立验证"].map((stage, i) => (
          <span key={stage}>
            <b>0{i + 1}</b>
            {stage}
          </span>
        ))}
      </div>
      <p className="muted" role="status">
        事件流：{connection} · 以下为日志组件示例，阶段进度尚未接入。
      </p>
      <div className="columns">
        <Panel title="终端输出">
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
              '--- a/repro.py\n+++ b/repro.py\n@@ -1 +1 @@\n-df["value"].astype(int)\n+df["value"].astype("Int64")'
            }
          />
          <p className="muted">CPU、内存、Worker 心跳和四维预算待接入。</p>
          <button disabled>暂停 · 待接入</button>{" "}
          <button disabled>取消 · 待接入</button>
        </Panel>
      </div>
    </>
  );
}
function Report() {
  return (
    <>
      <Panel title="验证结论组件预览">
        <p>当前任务尚无真实报告。以下展示全部五种裁决样式。</p>
        <div className="badge-list">
          {(Object.keys(verdictLabels) as Verdict[]).map((verdict) => (
            <StatusBadge key={verdict} status={verdict} />
          ))}
        </div>
      </Panel>
      <div className="columns">
        <Panel title="三段式验证">
          <ol className="checks">
            <li>
              环境准备 <span>待验证</span>
            </li>
            <li>
              原始故障复现 <span>待验证</span>
            </li>
            <li>
              独立验证 <span>待验证</span>
            </li>
          </ol>
        </Panel>
        <Panel title="适用范围与复现材料">
          <EmptyState title="尚无验证工件">
            条件、未验证边界、断言对比与复现包将在 M1 接入。
          </EmptyState>
          <button disabled>下载复现包 · 待接入</button>
        </Panel>
      </div>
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
