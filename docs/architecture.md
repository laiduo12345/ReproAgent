# 系统架构

## 研究对话

研究模型根据任务信息生成公开检索词。研究网关检查关键词是否包含明显密钥、本地路径等敏感内容，按任务授权、预算和租约调用社区检索与公开网页读取工具。抓取器仅访问通过公网地址检查的 HTTPS 目标。网页正文按偏移量、长度和检索词切片，不同切片分别缓存。

澄清阶段只挂载当前对话的用户附件，首轮给出元信息和小文件预览。研究阶段从目标确认快照取得实验输入，补研消息中的参考附件另行授权。只读工具 `list_task_inputs` 列出文件和用途，`read_artifact_slice` 在脱敏后按行或字节读取。参考附件不会自动进入实验。

研究模型可通过 `inspect_environment` 查看同一 Docker 引擎的受限清单，使用 `validate_plan_environment` 预检镜像、Python、离线依赖、主机资源和网络权限。提交 `submit_plan` 时宿主再次校验证据引用、环境、脚本语法、入口路径及断言 ID，出现错误时模型可以在剩余步数内修正。研究工具不能执行实验或拉取镜像。

Worker 将同一次运行的失败诊断汇总到一个研究作业，保存原始裁决和可用报告。模型通过 `assess_failure` 选择停止、追问或补研。编排器在同一事务中归档运行并以运行编号去重入队，处理前核对来源和冻结版本。暂停、取消、审批拒绝、预算及租约失效仍由控制平面处理。用户反馈和失败补研均可修订完整方案，变更只进入新草稿，确认后才冻结新资料包。

研究消息按任务修订和命令号去重。Worker 每次写回都检查作业租约，新输入落库后旧作业不能发布。Worker 和 API 在同机使用每个租约独立的有界共享内存传输实时预览。读取失败时继续展示持久化的研究进度。Windows、Linux 和 Python 3.13 以上的其他 POSIX 环境支持实时预览。API 和 Worker 须共享同一内存命名空间。

研究在已完成的公开检索和已校验的结构化模型输出处保存断点，按原作业、目标、输入快照、补充条件、授权范围和内容摘要校验。手动重试创建新作业，复用有效断点。检索缓存命中不再发起外部请求或占用新检索额度。失败后的旧方案需要重新核验实验输入、证据、环境和适用性，结果走正常草稿发布与审阅流程。

## 当前结构

React 工作台通过 `/api/health` 检查 FastAPI 进程是否可达。Web 入口位于 `apps/web/`，后端入口位于 `backend/src/reproagent/api/main.py`。

Web 使用 React Router、TanStack Query、Zustand 和 Tailwind CSS v4，提供默认 Research Agent 对话首页（`/`）及任务、资源和模型配置等工作台路由。Web 客户端与 MSW 共用 FastAPI OpenAPI 生成的类型。在 Mock 模式下，对话和表单创建的任务共用任务记录，后续页面读取同一任务的确认版本、进度、事件和报告。普通开发和默认生产构建使用真实 API，UI-01 至 UI-05 的全流程联调见 [#20](https://github.com/laiduo12345/ReproAgent/issues/20)。启动和生成命令见[开发指南](development.md)。

`backend/src/reproagent/infrastructure/sandbox/` 实现 `SandboxProvider` 的 Docker 适配器，负责环境体检、非特权断网容器、命令输出、资源采样、工作区快照克隆及只读工件。沙箱运行于本地 Linux Docker Engine。适配器可按任务写入共享的 SQLite 沙箱状态。验证命令见[开发指南](development.md#docker-沙箱运行时)。

控制平面提供任务 REST、工件下载和 SSE，使用 SQLite 保存对话、审阅版本和事件。SSE 与历史查询读取同一事件仓储，支持心跳和游标续传。控制平面在两次确认事务中分别入队研究和执行作业。独立 Worker 进程通过 SQLite 租约领取作业，后台线程续租，完成时在同一事务更新任务、作业、运行结果与相关事件。Worker 通过领域端口调用 Agent、沙箱、验证器、报告生成器及复现包打包器。

目标确认前的澄清由单个 API 进程管理。用户输入和轮次在同一 SQLite 事务登记，提交后由应用生命周期内的异步任务调用模型。每个任务至多有一轮生成中。新输入或停止操作先固化已生成的部分正文，再取消旧模型调用。完成时核对轮次和任务修订号，只有当前轮能更新目标卡片。进程重启时把未完成的轮次标记为失败，提示用户继续，避免自动重复外发。临时网络错误由澄清调用在本轮内退避重试，等待可取消。手动重试创建独立轮次并引用原输入，旧轮的停止请求不会影响新轮。数据库只保存处理步骤，模型摘要留在实时通道。

普通任务事件仍走持久事件仓储。可选的澄清流通过内存订阅把模型增量送到同一 SSE 连接，慢订阅者用快照追上当前内容。关闭页面只释放订阅。此部署需保持一个 API 进程，研究和执行 Worker 仍可独立运行。

[Resource Supervisor](development.md#启动-resource-supervisor) 独立轮询同一 SQLite WAL 数据库，处理取消、手动停止或释放、租约失效、单步超时和 TTL 到期。它通过本机 Docker Engine 核验容器归属与实际运行状态，回写沙箱状态并追加清理审计。任务终态和断点恢复由编排器负责。

本机通过[模型配置接口](api.md#模型配置和单次探测)管理供应商、凭据引用、模型和双角色默认值。密钥只在宿主凭据库或环境变量中。任务授权记录绑定角色选择，API 与 Worker 在每轮开始时读取同一份配置。同轮重试沿用该轮客户端，外发前校验授权、连接和凭据版本。切换通过 SSE 更新页面，每次模型调用单独记录用量和计价依据。

## 多轮工具调用

[AgentLoop](../backend/src/reproagent/application/agents/loop.py) 已接入 OpenAI 兼容 API 的澄清、研究、反馈补研和失败分析。执行代理迁移安排在阶段 3。Codex CLI 继续使用原流程。

调用方提供已绑定任务和角色的 FastMCP 客户端、初始消息及[终结工具](../backend/src/reproagent/application/agents/terminals.py)。循环读取工具定义，逐项调用网关，将结果作为不可信数据回填。过大的输出归档为工件，累计消息超限时按完整回合移出旧记录。循环保留初始消息和最近一组调用及结果，仍超限就停止。

工具开始事件只包含固定摘要，网关单独记录完成、拒绝或失败。模型预览使用临时通道。研究方案需通过引用、Oracle 和适用的环境检查。提交修复时由宿主检查沙箱是否就绪，最终验收仍由独立验证器负责。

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
