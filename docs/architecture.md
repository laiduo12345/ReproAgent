# 系统架构

## 当前结构

React 工作台通过 `/api/health` 检查 FastAPI 进程是否可达。Web 入口位于 `apps/web/`，后端入口位于 `backend/src/reproagent/api/main.py`。

Web 已提供六个核心页面的 M0 路由和基础组件，使用 React Router、TanStack Query 和 Zustand。Web 客户端与 MSW 共用 FastAPI OpenAPI 草案生成的类型。Mock 模式提供两阶段确认、历史分页、实时事件、报告和下载样例。普通开发和默认生产构建使用真实 API，当前业务接口由 M1 接入。启动和生成命令见[开发指南](development.md)。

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
