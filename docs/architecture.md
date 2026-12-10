# 系统架构

## 当前结构

React 工作台通过 `/api/health` 检查 FastAPI 进程是否可达。Web 入口位于 `apps/web/`，后端入口位于 `backend/src/reproagent/api/main.py`。

Web 使用 React Router、TanStack Query、Zustand 和 Tailwind CSS v4，提供默认 Research Agent 对话首页（`/`）及六个工作台路由。Web 客户端与 MSW 共用 FastAPI OpenAPI 生成的类型。在 Mock 模式下，对话和表单创建的任务共用任务记录，后续页面读取同一任务的确认版本、进度、事件和报告。普通开发和默认生产构建使用真实 API，前端已接入现有业务契约，已对接真实 SQLite API 与离线 Worker。启动和生成命令见[开发指南](development.md)。

Web 的 M1 任务页面位于 `apps/web/src/m1/`，通过现有 OpenAPI 类型读取任务、目标、方案、进度、报告及事件。Mock 实验数据持久化在浏览器本地以支持刷新演示，真实模式以服务端为准。目标文本编辑、附件和公开链接导入走正式 API；预算等完整草稿编辑、控制与资源遥测通过前端 Mock 适配层演示，接入边界见[开发指南](development.md#前端-m1-演示与契约生成)。

`backend/src/reproagent/infrastructure/sandbox/` 实现 `SandboxProvider` 的 Docker 适配器，负责环境体检、非特权断网容器、命令输出、资源采样、工作区快照克隆及只读工件。沙箱运行于本地 Linux Docker Engine。适配器可按任务写入共享的 SQLite 沙箱状态。验证命令见[开发指南](development.md#docker-沙箱运行时)。

控制平面提供任务 REST、工件下载和 SSE，使用 SQLite 保存对话、审阅版本和事件。SSE 与历史查询读取同一事件仓储，支持心跳和游标续传。控制平面在两次确认事务中分别入队研究和执行作业。独立 Worker 进程通过 SQLite 租约领取作业，后台线程续租，完成时在同一事务更新任务、作业、运行结果与相关事件。Worker 通过领域端口调用 Agent、沙箱、验证器、报告生成器及复现包打包器。当前命令行入口装配离线 Stub。启动与验证方式见[开发指南](development.md#启动离线-worker)。

## 模块职责

课程设计以单机部署为目标。用户确认复现目标后，后台任务整理技术讨论中的候选修复、在隔离容器中复现和测试，并输出验证报告和复现包。

| 目录 | 职责 |
| --- | --- |
| `apps/extension/` | 从用户主动选择的讨论页面发起任务 |
| `apps/tauri/` | Windows 桌面和移动客户端，共用后端 API |
| `backend/src/reproagent/api/` | 提供任务 REST 接口和 SSE 进度事件 |
| `backend/src/reproagent/domain/` | 定义任务状态、实验模型和验收标准 |
| `backend/src/reproagent/application/` | 编排研究、实验、验证和报告 |
| `backend/src/reproagent/infrastructure/` | 适配 SQLite、本地工件、Docker、Codex App Server 和 MCP |
| `backend/src/reproagent/supervisor/` | 作为独立进程监控资源并回收超时实验 |

四部分详细职责边界与跨模块接口契约见[架构分工与模块契约](work-division-and-contracts.md)；完整设计依据见[Assignment 2 系统设计](reference/assignment2/assignment2.md)与[ReproAgent SRS](reference/srs/ReproAgent_SRS.pdf)。
