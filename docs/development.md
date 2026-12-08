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

演示包含 `/tasks`、`/tasks/:id/chat`、`/tasks/:id/research`、`/tasks/:id/execution`、`/tasks/:id/report`、`/settings`。任务列表可搜索和筛选；执行页可筛选日志、分页查看历史，并消费有限 SSE 样例。可打开 `/tasks/demo-4/execution` 查看日志和 Diff，`/tasks/missing/chat` 查看错误重试，搜索不存在的标题查看空态。业务确认、创建、暂停、下载与模型保存仍待 M1/M2 接入。

TanStack Query 管理请求和缓存，Zustand 保存当前会话的列表筛选。设计规范见 [DESIGN.md](../apps/web/DESIGN.md)，状态值对齐领域枚举。`src/api/demo.ts` 与 MSW 的任务/事件 REST 形状是临时前端契约；需 Part 2 确定字段、分页游标、版本确认请求以及各事件 payload 后再替换。Mock 提供全部任务状态与五种等待原因的静态样例，未实现服务端状态转换、真实研究或执行。

`apps/web/openapi.json` 是现有 FastAPI 的导出快照，`src/api/generated.ts` 仅由此生成正式 API 类型，当前只包含健康接口。更新方式（从 `apps/web/` 执行）：

```sh
npm run api:snapshot
npm run api:generate
```

导出需要已完成 `backend/` 的 `uv sync --locked`。也可启动 8010 端口的本地 API，运行 `npm run api:generate:live` 直接从 `/openapi.json` 更新类型；提交前应同时刷新快照。不要手工修改生成文件，不能把临时 Mock 字段当成正式后端接口。

`npm test` 验证 Mock 状态覆盖、分页、SSE 游标和事件去重。当前演示 SSE 会发送六条事件后断开，EventSource 会自动重连并使用 `Last-Event-ID`；完整连接生命周期、持久游标和故障恢复属于 M2。首次页面加载会重新获取样例。

## 验证

- 前端在 `apps/web/` 运行 `npm run build`，执行 TypeScript 检查和生产构建。
- 前端 Mock 契约验证在 `apps/web/` 运行 `npm test`。浏览器检查六个页面、搜索/筛选、日志分页与过滤、未知任务错误态，以及桌面和窄屏布局。
- 后端启动后调用健康检查，并按 API 契约核对响应。[健康检查](http://127.0.0.1:8010/api/health) · [API 契约](api.md)
- 在 `backend/` 运行 `uv run --locked python -m unittest discover -s tests`，验证领域模型序列化和哈希校验。

本地实验数据、数据库和运行日志统一放在仓库根目录的 `var/`，该目录由 Git 忽略。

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
