# 开发指南

后端需要 Python 3.12 及以上和 uv，前端需要 Node.js 22.12 及以上和 npm。使用仓库中的锁文件安装依赖。

## 本地启动

在第一个终端从仓库根目录启动 API。

```sh
cd backend
uv sync --locked
uv run --locked uvicorn reproagent.api.main:app --reload --port 8010
```

在第二个终端从仓库根目录启动 Web 工作台。

```sh
cd apps/web
npm ci
npm run dev
```

打开工作台查看 API 连接状态。Vite 开发服务器将 `/api` 请求代理到 `127.0.0.1:8010`。[Web 工作台](http://127.0.0.1:5173) · [FastAPI 接口文档](http://127.0.0.1:8010/docs)

## 前端 M0 演示与契约生成

在 `apps/web/` 执行 `npm run dev:mock` 可独立启动 MSW 演示，无需后端。普通 `npm run dev` 使用真实 API，当前只检查健康状态，业务页面显示待接入。生产构建默认使用真实模式。演示模式不得用于业务验收。

演示包含 `/`（默认 Research Agent 对话首页，含 Tool Gateway 工具列表与传统表单新建弹窗）、`/tasks`、`/tasks/:id/chat`、`/tasks/:id/research`、`/tasks/:id/execution`、`/tasks/:id/report`、`/settings`。首页支持通过快捷场景或输入文本体验 Research Agent 调用平台工具生成目标卡片、冻结方案包并移交 Execution Agent 的完整演示；任务列表可按名称或编号搜索，也可以按状态筛选。打开 `/tasks/demo-flow/chat`，使用顶部“演示推进”按钮走完目标确认、方案确认、暂停、恢复与完成。状态保存在当前页面的 Mock 中，直接刷新可重新开始。真实业务操作仍待 M1/M2 接入。

打开 `/tasks/demo-4/execution` 检查历史日志分页、关键字筛选和 Diff。初始显示 3 条历史日志，点击“加载下一页历史”后显示 6 条。点击“播放实时日志演示”后分两次收到新增事件。演示结束后，可再次加载历史，确认重叠事件只显示一次。打开 `/tasks/missing/chat` 可检查错误重试，搜索不存在的标题可检查空态。

前端采用 Tailwind CSS v4 与 `lucide-react` 构建深色工作台，TanStack Query 管理请求和缓存，Zustand 保存当前会话的列表筛选。设计规范见 [DESIGN.md](../apps/web/DESIGN.md)，状态值对齐领域枚举。任务摘要、事件信封、分页游标和 `log` 样例参考 [Part 2 契约草案](https://github.com/laiduo12345/ReproAgent/pull/36)。Mock 覆盖全部任务状态与五种等待原因的展示，流转演示专用请求仅由 MSW 响应。正式业务类型和确认请求随 Part 2 契约冻结后接入。

`apps/web/openapi.json` 是现有 FastAPI 的导出快照，`src/api/generated.ts` 仅由此生成正式 API 类型，当前只包含健康接口。更新方式（从 `apps/web/` 执行）：

```sh
npm run api:snapshot
npm run api:generate
```

导出需要已完成 `backend/` 的 `uv sync --locked`。也可启动 8010 端口的本地 API，运行 `npm run api:generate:live` 直接从 `/openapi.json` 更新类型；提交前应同时刷新快照。不要手工修改生成文件，不能把临时 Mock 字段当成正式后端接口。

`npm test` 验证 Mock 状态流转、版本冲突、历史分页、SSE 游标和事件去重。演示 SSE 使用 `after_seq` 或 `Last-Event-ID` 补拉，用 `demo-end` 通知页面主动关闭连接。完整断线恢复属于 M2。

## 验证

- 前端在 `apps/web/` 运行 `npm run build`，执行 TypeScript 检查和生产构建。
- 前端 Mock 契约验证在 `apps/web/` 运行 `npm test`。浏览器检查六个页面、搜索/筛选、日志分页与过滤、未知任务错误态，以及桌面和窄屏布局。
- 后端启动后调用健康检查，并按 API 契约核对响应。[健康检查](http://127.0.0.1:8010/api/health) · [API 契约](api.md)
- 在 `backend/` 运行 `uv run --locked python -m unittest discover -s tests`，验证领域模型序列化和哈希校验。

本地实验数据、数据库和运行日志统一放在仓库根目录的 `var/`，该目录由 Git 忽略。

## 初始化或升级 SQLite

在 `backend/` 执行迁移命令。首次执行会创建仓库根目录下的 `var/reproagent.sqlite3`，重复执行会应用尚未安装的迁移并保留已有数据。API 启动仍可独立检查健康状态。

```sh
uv run --locked python -m reproagent.infrastructure.storage migrate
```

可加 `--db-path <文件路径>` 初始化独立数据库。相对的自定义路径从当前目录解析。SQLite 需支持严格类型表和 JSON 函数，本地验收使用 uv 管理的 CPython 3.12。API、Worker 和 Resource Supervisor 接入存储时，从 `reproagent.infrastructure.storage` 导入 `connect` 打开已初始化的数据库，操作完成后关闭连接。多语句写入使用显式 SQL 事务。

SQLite 离线验收使用临时目录，可在 `backend/` 运行 `uv run --locked python -m unittest discover -s tests -p test_sqlite_storage.py`。

## Agent 接入原型

在 `backend/` 安装锁定依赖后，可以运行以下离线单测。

```sh
uv run --locked python -m unittest discover -s tests -p test_agent_adapters.py -v
```

用已在宿主机完成登录的 Codex CLI 验证真实回合。从 `backend/` 执行以下命令，预期输出包含 `REPROAGENT_OK`。每次调用创建一个临时只读会话，默认拒绝审批请求。集成方可通过 `on_item` 监听工具与文本事件，或通过异步 `on_approval` 处理当前回合的审批请求。

```sh
uv run --locked python -c "import asyncio; from reproagent.infrastructure.agent.codex import CodexAppServerClient; print(asyncio.run(CodexAppServerClient().run('Reply only with REPROAGENT_OK. Do not use tools.')).text)"
```

Windows 下会从 PATH 查找原生 Codex，或从 npm 启动器定位同一安装中的原生程序。自定义安装可通过 `CodexAppServerClient(executable=...)` 传入 `codex.exe` 的完整路径。

也可用提供 Chat Completions 的兼容服务运行同一提示词。在宿主机配置 `REPROAGENT_MODEL_BASE_URL`（包含供应商要求的路径前缀，例如 `/v1`）、`REPROAGENT_MODEL` 和可选的 `REPROAGENT_MODEL_API_KEY`。远程服务使用 HTTPS。

```sh
uv run --locked python -c "import asyncio, os; from reproagent.infrastructure.agent.adapters import ModelAgentBackend; from reproagent.infrastructure.agent.openai_compatible import OpenAICompatibleModel; model = OpenAICompatibleModel(base_url=os.environ['REPROAGENT_MODEL_BASE_URL'], model=os.environ['REPROAGENT_MODEL'], api_key=os.getenv('REPROAGENT_MODEL_API_KEY')); print(asyncio.run(ModelAgentBackend(model).run('Reply only with REPROAGENT_OK.')).text)"
```

两个后端共用 `run(prompt)` 接口。兼容服务可以通过 `complete(messages, tools=...)` 返回待处理的函数调用，由调用方决定是否执行。凭据由宿主机控制平面持有，调用方不得将凭据写入提示词、工件或 Docker 容器配置。

## Docker 沙箱 PoC

在 Linux 或 WSL 2 中使用 Docker CLI 和本地 Docker Engine。Docker 须支持 cgroup v2 的 CPU、内存、swap 和 PID 限额，并启用默认 seccomp。用 `docker -H unix:///var/run/docker.sock info` 确认可访问本地服务后，从 `backend/` 运行以下命令。补丁重演测试需要 Git。

```sh
uv run --locked python -m reproagent.infrastructure.sandbox.poc --pull
REPROAGENT_DOCKER_TESTS=1 uv run --locked python -m unittest discover -s tests -p test_sandbox_poc.py -v
```

首次运行用 `--pull` 拉取官方 Python 镜像，已有镜像时可省略。实验容器全程断网。运行结果与清理状态保存在 `var/sandbox-poc/<run_id>/result.json`，通过运行检查后会在同目录导出 `changes.patch`。

## pandas CSV Int64 黄金案例

该夹具供 M1 联调使用，需要 uv 和 Git。它使用独立的 Python 3.11 环境，锁定 pandas 2.2.3 和 NumPy 1.26.4。从仓库根目录运行以下命令。

```sh
uv sync --locked --project tests/e2e_cases/case_pandas_csv_dtype --python 3.11
uv run --locked --project tests/e2e_cases/case_pandas_csv_dtype python tests/e2e_cases/case_pandas_csv_dtype/run_case.py
uv run --locked --project tests/e2e_cases/case_pandas_csv_dtype python -m unittest discover -s tests/e2e_cases/case_pandas_csv_dtype -p test_fixture.py -v
```

重演器连续三次确认原始脚本因 `id` 列被推断为 `float64` 而触发业务断言，再在临时副本应用参考补丁。冻结 Oracle 验证 `id` 列为 `Int64`、缺失值保留为 `<NA>`、非空整数值和顺序保持一致。成功时输出 `PASS`，日志和逐项断言结果保存在 `var/golden-pandas-case/<run_id>/`。
