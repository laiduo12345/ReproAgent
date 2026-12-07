# ReproAgent

ReproAgent 是面向依赖冲突、配置错误等开发故障的本地排错与复现实验工具。课程设计中的流程包括整理技术讨论、确认复现目标、在隔离环境中测试候选修复，以及生成验证报告和复现包。

## 仓库结构

```text
ReproAgent/
├── apps/
│   ├── web/                    # React + TypeScript 工作台
│   ├── extension/              # 浏览器扩展，预留
│   └── tauri/                  # Windows 桌面端和移动端，预留
└── backend/
    └── src/reproagent/
        ├── api/                # FastAPI 的 REST 和 SSE 接口
        ├── domain/             # 任务状态、验收标准和领域模型
        ├── application/        # 任务编排、验证和报告用例
        ├── infrastructure/     # SQLite、本地工件、Docker、Codex 和 MCP 适配器
        ├── worker/             # 后台任务执行进程
        └── supervisor/         # 独立资源监督进程
```

当前可以启动 API 和 Web 工作台，工作台会通过 `GET /api/health` 检查连接。其余客户端、SSE 和后端业务模块为后续实现预留目录或入口。开发过程中产生的数据库、实验文件和日志统一放在仓库根目录的 `var/` 下，由 Git 忽略。

## 本地开发

在 Windows、Linux 或 WSL 上可以启动此骨架。后端需要 Python 3.12 及以上和 uv，前端需要 Node.js 22.12 及以上和 npm。依赖版本分别由 `backend/uv.lock` 和 `apps/web/package-lock.json` 锁定。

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

Vite 开发服务器将 `/api` 请求代理到 `127.0.0.1:8010`。打开工作台查看 API 连接状态，或在 API 文档中调用健康检查。[Web 工作台](http://127.0.0.1:5173) · [API 文档](http://127.0.0.1:8010/docs)

在 `apps/web` 下运行 `npm run build` 可以执行 TypeScript 检查并构建前端。
