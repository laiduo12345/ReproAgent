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

## 验证

- 前端在 `apps/web/` 运行 `npm run build`，执行 TypeScript 检查和生产构建。
- 后端启动后调用健康检查，并按 API 契约核对响应。[健康检查](http://127.0.0.1:8010/api/health) · [API 契约](api.md)

本地实验数据、数据库和运行日志统一放在仓库根目录的 `var/`，该目录由 Git 忽略。

## Docker 沙箱 PoC（M0 / Issue #9）

在 Linux / WSL 2 中确认 `docker info` 可用、启用 cgroup v2 和默认 seccomp，再从 `backend/` 运行：

```sh
uv run --locked python -m reproagent.infrastructure.sandbox.poc --pull
REPROAGENT_DOCKER_TESTS=1 uv run --locked python -m unittest discover -s tests -p test_sandbox_poc.py -v
```

`--pull` 仅在准备期拉取固定官方 Python 镜像；后续可省略，以本地镜像断网执行。实验使用非特权容器，自动导出文件补丁并回收容器。每次运行的证据保存在 `var/sandbox-poc/<run_id>/`。环境条件、资源限额、失败清理与完整验收步骤见 [Docker 沙箱 PoC](sandbox-poc.md)。
