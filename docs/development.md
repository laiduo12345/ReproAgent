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

## 前端 M1 演示与契约生成

在 `apps/web/` 执行 `npm run dev:mock` 可独立启动 MSW 演示，无需后端。普通 `npm run dev` 与默认生产构建使用真实 API，五个任务页面直接调用现有 OpenAPI 契约，读取 SQLite 持久化的任务与版本，接口错误显示重试入口，不回退到 Mock。启动离线 Worker 可验证 API 闭环，其 `INCONCLUSIVE` 报告不代表真实 Docker/Agent 验证通过。

在 `/` 通过 Research Agent 对话或传统表单创建演示任务，两种入口创建的任务都会出现在侧栏与 `/tasks`。首页的 Tool Gateway 轨迹使用 pandas 样例。任务页可生成目标草稿、编辑目标/环境/预算、保存新版本，并通过按钮或精确文字 `确认目标 vN` 确认该版本。未保存修改会阻止确认；保存后必须重新审阅。确认版本冲突会显示错误并刷新待审阅数据。研究页支持指定方案验证、自动探索下的单方案/多方案选择，未选择时禁止提交。

Mock 任务、消息、已保存目标与确认/运行状态存于当前浏览器来源的 `localStorage`（键 `reproagent:m1-mock:v1`），刷新可恢复；未发送消息和未保存目标编辑存于 `sessionStorage`，刷新仍可恢复。不要将演示存档作为服务端事实来源。需要重新初始化时，在浏览器开发者工具删除该来源的上述演示键后刷新；存储写入失败会显式报错。

任务对话页支持逐个选择或拖入文本/CSV/日志/配置附件（每个不超过 1 MiB）以及 HTTP(S) 公开链接导入。Mock 仅保存文件文本与链接，不访问远端网页。真实模式使用 multipart 上传（每份最多 20 MiB），公开链接导入支持 GitHub Issue/评论和 Stack Overflow 问题/回答，返回的正文按不可信纯文本显示，来源与附件可追溯。上游读取失败会显示错误并保留链接。目标、实际现象和预期支持真实 PATCH 保存新版本，预算、环境和研究模式更新尚缺正式契约，对应编辑控件在真实模式禁用。

打开 `/tasks/demo-4/execution` 检查历史分页、关键字筛选、暂停自动滚动与 Diff。执行页自动订阅 SSE，将历史与实时重叠事件按 ID 去重，按 Run 隔离日志。Mock 流播放后主动结束，可手动重连；暂停/恢复/取消即时更新任务，刷新保留状态。CPU、内存、时限、Token 与心跳是明确标注的固定样例，Diff 随演示阶段更新，均非真实采样。完成可交互演示任务后，报告页展示三段式结论、条件/未验证边界、断言逐项对比，支持 UTF-8 文本工件预览（最多 1 MiB，支持不带扩展名的工件编号；二进制提示下载）、单工件与复现 ZIP 下载。打开 `/tasks/missing/chat` 可检查错误重试，搜索不存在的标题可检查空态。

TanStack Query 管理请求和缓存，Zustand 保存任务列表的搜索和筛选条件。MSW 按 [API 契约](api.md#任务生命周期) 提供任务、两阶段确认、进度、报告、下载和事件端点，覆盖全部任务状态与五种等待原因。演示版草稿生成与完成使用 `/api/mock/tasks/:id/advance`，暂停/恢复/取消使用 `/api/mock/tasks/:id/control`。页面布局和组件见 [DESIGN.md](../apps/web/DESIGN.md)。

`src/m1/` 实现目标、方案、执行与报告页面，`src/api/client.ts` 使用 `src/api/generated.ts` 的正式类型。文字确认会将当前版本引用与任务修订号放在 `reviewed_goal` 中，提交后读取任务状态。Mock 的完整目标编辑、输入和控制通过 `src/api/preview.ts` 的 `/api/mock/tasks/:id/{goal,attachments,import-url,control,telemetry}` 演示；这组路径不是正式后端接口。待 Part 2 补齐预算/环境/研究模式更新、暂停/恢复/取消、Diff 和资源遥测后，再替换对应 Mock 能力。

从 `apps/web/` 运行以下命令，经后端离线导出任务生命周期与健康检查契约，再从快照生成 TypeScript。提交时一起更新 `openapi.json` 和 `src/api/generated.ts`。

```sh
npm run api:snapshot
npm run api:generate
```

离线导出需要在 `backend/` 运行过 `uv sync --locked`。联调时也可用 `npm run api:generate:live` 从本地 API 的 `/openapi.json` 生成类型，提交前再运行上述命令同步快照和类型。

`npm test` 验证 Mock 状态/版本流转、并发保存、按钮/文字确认、暂停取消、附件边界、事件去重与下载内容，并通过 Testing Library 验证必须主动选择候选、脏目标不能确认和五态报告。历史与 SSE 使用同一 `TaskEvent` 类型。完整断线恢复和长日志虚拟化属于 M2。

### M1 联调验收

可在独立的 `REPROAGENT_DB_PATH` 数据库下启动 API 与 `--mode stub` Worker，再运行普通 `npm run dev`。通过表单提供 `目标：`、`实际：`、`预期：`，上传 `tests/e2e_cases/case_pandas_csv_dtype/sample.csv`，修改并保存目标新版本，在对话中确认该版本，然后选定研究方案进入执行。刷新后任务/版本保持，SSE 展示 Stub 阶段和日志；报告返回 `INCONCLUSIVE`，可预览报告与下载复现包。这条流程验证真实 API、SQLite、Worker 和 Web 的连接，未验证真实沙箱修复能力。

本次公开链接成功抓取未完成外网验收：上游请求返回 `import_failed`，已验证错误提示和链接保留。成功导入的消息来源展示与不可信纯文本渲染由组件测试覆盖。

## 验证

- 前端在 `apps/web/` 运行 `npm run build`，执行 TypeScript 检查和生产构建。
- 前端 Mock 契约验证在 `apps/web/` 运行 `npm test`。浏览器检查首页对话、表单建单、任务确认、日志分页与过滤、报告下载，以及桌面和窄屏布局。
- 后端启动后调用健康检查，并按 API 契约核对响应。[健康检查](http://127.0.0.1:8010/api/health) · [API 契约](api.md)
- 在 `backend/` 运行 `uv run --locked python -m unittest discover -s tests`，验证领域模型序列化和哈希校验。

本地实验数据、数据库和运行日志统一放在仓库根目录的 `var/`，该目录由 Git 忽略。

## 初始化或升级 SQLite

在 `backend/` 执行迁移命令。首次执行会创建仓库根目录下的 `var/reproagent.sqlite3`，重复执行会应用尚未安装的迁移并保留已有数据。API 和 Worker 启动时也会自动应用迁移。导出 OpenAPI 不打开数据库。

```sh
uv run --locked python -m reproagent.infrastructure.storage migrate
```

可加 `--db-path <文件路径>` 初始化独立数据库。相对的自定义路径从当前目录解析。SQLite 需支持严格类型表和 JSON 函数，本地验收使用 uv 管理的 CPython 3.12。API、Worker 和 Resource Supervisor 接入存储时，从 `reproagent.infrastructure.storage` 导入 `connect` 打开已初始化的数据库，操作完成后关闭连接。多语句写入使用显式 SQL 事务。

SQLite 离线验收使用临时目录。可在 `backend/` 运行 `uv run --locked python -m unittest discover -s tests -p test_sqlite_storage.py`，验证初始化、从 v1 升级及保留已有数据。运行 `uv run --locked python -m unittest discover -s tests -p test_task_orchestration.py`，验证两阶段确认、并发修订冲突和入队失败回滚。

## 启动离线 Worker

在独立终端从仓库根目录启动 Worker。

```sh
cd backend
uv run --locked python -m reproagent.worker --mode stub
```

Worker 启动时会应用 SQLite 迁移，默认与控制平面使用仓库的 `var/reproagent.sqlite3`。在 API 和 Worker 的终端中设置相同的 `REPROAGENT_DB_PATH` 可使用隔离数据库。Worker 的 `--db-path` 参数优先于环境变量。工件写入数据库同目录的 `artifacts/`。加 `--once` 可消费至多一个作业后退出，否则 Worker 持续轮询队列。使用 Ctrl+C 停止。

目标确认后，Worker 消费研究作业并发布待确认方案。方案确认后，Worker 依次运行模拟基线、候选执行、验证与报告打包。Stub 模式无需模型、网络或 Docker，报告裁决为 `INCONCLUSIVE`。在 `backend/` 运行 `uv run --locked python -m unittest discover -s tests -p test_worker.py -v` 可验证两阶段确认、SQLite 租约与独立 Worker 进程的完整流程。验证真实 API 与 SSE 时，在 `backend/` 运行 `uv run --locked python -m unittest discover -s tests -p test_task_api.py -v`。测试用临时数据库新建任务，发起两次确认，启动独立 Worker，读取报告与下载，并以本地 HTTP 流验证心跳和续传。手动联调可在 [FastAPI 接口文档](http://127.0.0.1:8010/docs) 按 [任务生命周期](api.md#任务生命周期) 提交目标和方案。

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

## Docker 沙箱运行时

`DockerSandboxProvider` 实现 [SandboxProvider 端口](../backend/src/reproagent/domain/ports.py#L229)。运行需要 Linux 或 WSL 2、Python 3.12+、Git，以及可访问本地 Docker socket 的 Docker Engine。主机体检核对 cgroup v2、默认 seccomp、资源控制、可用 CPU、内存及 Docker 数据目录和实验临时目录的磁盘空间。体检不通过时抛出带具体原因的 `EnvironmentUnsupported`，其裁决值为 `ENVIRONMENT_UNSUPPORTED`。

- 镜像须为 Linux Python 镜像，提供 `/usr/local/bin/python`，且不声明额外可写卷。若镜像未缓存，控制平面仅在 `setup_network_hosts` 批准相应仓库后拉取。用镜像 ID 创建容器和克隆，容器全程使用 `--network=none`。Docker 守护进程的镜像源及传输端点由宿主机配置管理。
- 声明 Python 依赖时，向 Provider 传入仅包含所需 wheel 的 `wheelhouse`。运行时复制一份只读输入，通过 `pip --no-index` 在容器内安装。实验可写工作区为 16 MiB tmpfs，快照保留常规文件和目录及文件可执行位。快照由同一 Provider 持有，完成使用后可调用 `release_snapshot`，退出 Provider 的异步上下文时会统一释放。
- 在首条命令前调用 `mount_readonly(sandbox_id, path, artifact)`。Provider 从 `ArtifactStore` 核验文件摘要和大小后，将文件呈现在容器内的 `/oracle/<path>`。调用者可使用 `sample_resources` 取得活动容器的 CPU 毫核数和内存字节数。
- 用 `SandboxOwner` 绑定实际任务和可选的运行、作业 ID 后，Provider 会同步生命周期、配额、TTL 和容器引用至 SQLite。运行进程内按 TTL 停止容器，命令超时也会停止容器。退出异步上下文会销毁剩余容器，Worker 崩溃后的跨进程回收由 Resource Supervisor 负责。

在 `backend/` 中准备验收镜像并执行真实 Docker 测试：

```sh
uv sync --locked
docker -H unix:///var/run/docker.sock pull docker.io/library/python:3.12-slim-bookworm
REPROAGENT_DOCKER_TESTS=1 uv run --locked python -m unittest discover -s tests -p test_docker_sandbox_provider.py -v
docker -H unix:///var/run/docker.sock ps -a --filter label=io.reproagent.sandbox
```

测试检查 Docker 不可用及配额不足的错误、完整生命周期、运行中资源采样、命令输出截断、TTL 和命令超时回收、凭据隔离、离线安装、只读工件，以及独立克隆之间的文件隔离和 Git 补丁重演。Worker 命令行当前装配离线 Stub，真实端到端装配随验证器及报告模块联调。

## pandas CSV Int64 黄金案例

该夹具供 M1 联调使用，需要 uv 和 Git。它使用独立的 Python 3.11 环境，锁定 pandas 2.2.3 和 NumPy 1.26.4。从仓库根目录运行以下命令。

```sh
uv sync --locked --project tests/e2e_cases/case_pandas_csv_dtype --python 3.11
uv run --locked --project tests/e2e_cases/case_pandas_csv_dtype python tests/e2e_cases/case_pandas_csv_dtype/run_case.py
uv run --locked --project tests/e2e_cases/case_pandas_csv_dtype python -m unittest discover -s tests/e2e_cases/case_pandas_csv_dtype -p test_fixture.py -v
```

重演器连续三次确认原始脚本因 `id` 列被推断为 `float64` 而触发业务断言，再在临时副本应用参考补丁。冻结 Oracle 验证 `id` 列为 `Int64`、缺失值保留为 `<NA>`、非空整数值和顺序保持一致。成功时输出 `PASS`，日志和逐项断言结果保存在 `var/golden-pandas-case/<run_id>/`。
