# 系统架构

## 当前结构

React 工作台通过 `/api/health` 检查 FastAPI 进程是否可达。Web 入口位于 `apps/web/`，后端入口位于 `backend/src/reproagent/api/main.py`。

Web 采用 Tailwind CSS v4 与 `lucide-react` 构建单一深色工作台，提供默认 Research Agent 对话首页（`/`，展示 Tool Gateway 平台工具与实时任务画布）及六个核心页面路由与组件壳层，使用 React Router、TanStack Query 和 Zustand。`npm run dev:mock` 通过浏览器 MSW 提供对话建单演示、任务流转、历史分页和实时日志演示。正常开发和默认生产构建使用真实 API。正式 OpenAPI 类型与临时 Mock 类型分开维护，业务接口和确认门禁尚未接入。启动和生成命令见[开发指南](development.md)。

`backend/src/reproagent/infrastructure/sandbox/` 提供独立的 Docker 沙箱 PoC，通过本地 Docker CLI 验证隔离执行、文件补丁导出和容器回收。正式的 `DockerSandboxProvider` 仍在规划中。

## 规划中的模块

课程设计以单机部署为目标。用户确认复现目标后，后台任务整理技术讨论中的候选修复、在隔离容器中复现和测试，并输出验证报告和复现包。

| 目录 | 规划职责 |
| --- | --- |
| `apps/extension/` | 从用户主动选择的讨论页面发起任务 |
| `apps/tauri/` | Windows 桌面和移动客户端，共用后端 API |
| `backend/src/reproagent/api/` | 提供任务 REST 接口和 SSE 进度事件 |
| `backend/src/reproagent/domain/` | 定义任务状态、实验模型和验收标准 |
| `backend/src/reproagent/application/` | 编排研究、实验、验证和报告 |
| `backend/src/reproagent/infrastructure/` | 适配 SQLite、本地工件、Docker、Codex App Server 和 MCP |
| `backend/src/reproagent/worker/` | 作为独立进程消费任务并执行实验 |
| `backend/src/reproagent/supervisor/` | 作为独立进程监控资源并回收超时实验 |

四部分详细职责边界与跨模块接口契约见[架构分工与模块契约](work-division-and-contracts.md)；完整设计依据见[Assignment 2 系统设计](reference/assignment2/assignment2.md)与[ReproAgent SRS](reference/srs/ReproAgent_SRS.pdf)。
