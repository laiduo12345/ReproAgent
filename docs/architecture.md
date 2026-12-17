# 系统架构

## 当前结构

React 工作台通过 `/api/health` 检查 FastAPI 进程是否可达。Web 入口位于 `apps/web/`，后端入口位于 `backend/src/reproagent/api/main.py`。

远程客户端经同机 HTTPS 反向代理接入回环监听的 API。代理终止 TLS，API 统一检查来源和服务令牌，Worker 与 Supervisor 无需接触令牌。模型管理保留在本机模式，服务访问和任务外发分别授权。见[启用远程访问](development.md#启用远程访问)。

Web 使用 React Router、TanStack Query、Zustand 和 Tailwind CSS v4，提供默认 Research Agent 对话首页（`/`）及任务、资源和模型配置等工作台路由。Web 客户端与 MSW 共用 FastAPI OpenAPI 生成的类型。在 Mock 模式下，对话和表单创建的任务共用任务记录，后续页面读取同一任务的确认版本、进度、事件和报告。普通开发和默认生产构建使用真实 API，UI-01 至 UI-05 的全流程联调见 [#20](https://github.com/laiduo12345/ReproAgent/issues/20)。启动和生成命令见[开发指南](development.md)。

`backend/src/reproagent/infrastructure/sandbox/` 实现 `SandboxProvider` 的 Docker 适配器，负责环境体检、非特权断网容器、命令输出、资源采样、工作区快照克隆及只读工件。沙箱运行于本地 Linux Docker Engine。适配器可按任务写入共享的 SQLite 沙箱状态。验证命令见[开发指南](development.md#docker-沙箱运行时)。

控制平面提供任务 REST、工件下载和 SSE，使用 SQLite 保存对话、审阅版本和事件。SSE 与历史查询读取同一事件仓储，支持心跳和游标续传。控制平面在两次确认事务中分别入队研究和执行作业。独立 Worker 进程通过 SQLite 租约领取作业，后台线程续租，完成时在同一事务更新任务、作业、运行结果与相关事件。Worker 通过领域端口调用 Agent、沙箱、验证器、报告生成器及复现包打包器。

[Resource Supervisor](development.md#启动-resource-supervisor) 独立轮询同一 SQLite WAL 数据库，处理取消、手动停止或释放、租约失效、单步超时和 TTL 到期。它通过本机 Docker Engine 核验容器归属与实际运行状态，回写沙箱状态并追加清理审计。任务终态和断点恢复由编排器负责。

本机通过[模型配置接口](api.md#模型配置和单次探测)管理供应商、凭据引用、模型和双角色默认值。密钥只在宿主凭据库或环境变量中。任务授权记录绑定角色选择，API 与 Worker 在每轮开始时读取同一份配置。同轮重试沿用该轮客户端，外发前校验授权、连接和凭据版本。切换通过 SSE 更新页面，每次模型调用单独记录用量和计价依据。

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
