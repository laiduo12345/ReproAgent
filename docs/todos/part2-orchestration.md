# Part 2 TODO｜领域核心、任务编排与控制平面

- **独占目录**：`backend/src/reproagent/domain/`、`api/`、`application/`（编排/账本/恢复）、`infrastructure/storage/`、`worker/`
- **提交 Scope**：`domain`、`api`、`orchestrator`、`storage`、`worker`（遵守[代码协作规范](../contributing.md)）
- **参考实现**：OpenHands Event Stream（Append-only 事件总线）、确定性 FSM + Effect 分离 + 乐观锁、SQLite WAL + `BEGIN IMMEDIATE` 租约队列、原子文件发布模式
- **基线依据**：[架构分工与模块契约](../work-division-and-contracts.md) · [Assignment 2（第 2–3 章、ADR-01/02/03/06）](../reference/assignment2/assignment2.md) · [ReproAgent SRS](../reference/srs/ReproAgent_SRS.pdf)

---

## M0｜领域契约、端口协议与存储骨架冻结

### 阶段目标
率先冻结全局领域模型、跨模块 Python Protocol、SQLite Schema 与 OpenAPI 草案，为四个部分提供稳定并行开发基线。

### 实施清单
- [ ] **核心领域模型与枚举（`domain`）**：编写 `domain/enums.py`（三维正交状态：`TaskStatus` + `WaitingReason`、`RunStatus`、`SandboxStatus`、`VerificationVerdict`、`FactLevel`、`ResearchMode`）与 `domain/models.py`（`Task`、`GoalCardVersion`、`SourceEvidence`、`CandidateSolution`、`IssuePackageVersion`、`VerificationOracle`、`Confirmation`、`BaselineExperiment`、`SolutionAttempt`、`VerificationResult`、`RunManifest` 及 Canonical JSON SHA-256 哈希工具）。
- [ ] **跨模块端口协议（`domain`）**：编写 `domain/ports.py`，冻结契约 B/C/D 所需 `Protocol`：`ResearchRunner`、`ExecutionRunner`、`BudgetLedger`、`ArtifactStore`、`ApprovalBridge`、`SandboxProvider`、`VerificationRunner`、`ReportBuilder`。
- [ ] **数据库 Schema 与 WAL 初始化（`storage`）**：设计 SQLite WAL 迁移脚本（`PRAGMA journal_mode=WAL; synchronous=NORMAL; busy_timeout=5000;`），建表 `tasks`, `messages`, `goal_versions`, `package_versions`, `confirmations`, `runs`, `jobs`, `sandboxes`, `events`, `artifacts`, `budget_ledger`, `settings`。
- [ ] **OpenAPI 与 SSE 契约草案（`api`）**：更新 [API 契约](../api.md)，在 FastAPI 中声明核心路由 Pydantic Schema 与 SSE 事件信封，并提供 `openapi.json` 导出脚本。

### 跨部分配合
- **向全体交付**：发起 M0 契约基线 PR，组织 Part 1 / Part 3 / Part 4 联合评审 `domain/models.py`、`domain/ports.py`、SQLite `jobs`/`sandboxes` 表结构与 `openapi.json`。
- **配合 Part 1**：对齐 REST 响应结构、错误码格式、Dashboard 聚合指标与 SSE 事件类型枚举。
- **配合 Part 3 & Part 4**：对齐 `AgentRunner` / `SandboxProvider` / `VerificationRunner` 方法签名与异常类型，明确谁写事件、谁写状态。

### 阶段验收
- 契约基线 PR 合并至 `main`，包含 `domain/` 模型的序列化与哈希校验单测；
- `openapi.json` 可稳定导出并被 Part 1 生成 TS 类型。

---

## M1｜核心编排闭环、存储发布与 Worker 骨架

### 阶段目标
基于 Stub 先行跑通完整状态机与控制平面 API，再接入 Part 3 与 Part 4 真实实现，完成 `pandas CSV Int64` 单案全链路闭环。

### 实施清单
- [ ] **纯函数状态机与乐观锁（`orchestrator`）**：实现 `domain/state_machine.py` 合法转移表与守卫校验；在 `TaskRepository` 实现 `commit_transition(task_id, expected_revision, ...)` 防止并发状态覆盖。
- [ ] **两阶段版本化门禁（`orchestrator`）**：实现目标确认（同时支持显式按钮确认接口与对话文本确认语义识别触发，SRS 7.1）与方案包确认，强校验版本号与 `content_hash`，固化不可变版本与 `Confirmation` 存根（FR-11/12）。
- [ ] **事件流与原子工件库（`storage`）**：实现 Append-only `EventRepository`（单调 `seq` + `event_id`）与 `ArtifactStore`（`var/tmp/` 临时写 → SHA-256 → `os.replace` 原子发布 → 写库索引，支持切片读取）。
- [ ] **核心 REST 与 SSE 接口（`api`）**：实现任务 CRUD、对话消息与附件上传、URL 导入、两阶段确认、任务进度查询、报告与工件/复现包下载、以及基础 SSE 实时推送流（FR-01/02/20/21/24）。
- [ ] **SQLite 作业队列与 Worker 独立进程（`worker`）**：实现 `BEGIN IMMEDIATE` 原子领取 `jobs`、后台线程定期心跳续租（`lease_expires_at`）、按作业类型路由调用 Part 3（Research / Execution）与 Part 4（Baseline / Verification / Report）；提供 `FakeAgentRunner` 与 `FakeSandbox` 供无外部依赖测试。

### 跨部分配合
- **向 Part 1 交付**：M1 中期起提供可启动的真实 API + SSE（先配合 Stub 跑通前端全流程，随后无缝切换真实 Agent/Docker）。
- **集成 Part 3**：在 Worker 中装配 `ResearchRunner` 与 `ExecutionRunner`，注入 `ArtifactStore` 与事件发射回调，确保 Part 3 仅通过返回值/事件交接，不越权直写任务表。
- **集成 Part 4**：在 Worker 中按序编排 `HostPreflight -> BaselineRunner -> (对选定候选克隆沙箱 + ExecutionRunner + IndependentVerifier) -> ReportBuilder/ReproductionPackager`。

### 阶段验收
- 使用 Stub 的全状态机集成测试覆盖合法流转、非法跳过确认拦截、篡改版本哈希拦截；
- 切换真实 Part 3 & Part 4 后，API + Worker 双进程跑通 `pandas CSV Int64` 端到端闭环。

---

## M2｜预算熔断、崩溃恢复、分页同步与运行管理

### 阶段目标
补齐四维预算账本、取消/暂停/保留策略、Worker 崩溃断点恢复、执行阻塞回流与历史事件分页/增量同步。

### 实施清单
- [ ] **四维预算预留与成本账单（`orchestrator`）**：实现 `BudgetLedger` 原子预留（`reserve`）与结算（`settle`），覆盖搜索轮次、迭代上限、执行时限与 Token/费用（FR-27）；超额立即熔断并挂起 `WAITING_USER(budget_exhausted)`；按任务聚合模型/检索/计算成本（标明实际值 vs 预估值及依据 FR-28），并分别记录环境准备下载耗时与本地调度耗时（SRS 7.2）。
- [ ] **暂停、恢复、取消与保留策略（`orchestrator` / `api`）**：实现 `PAUSED`（记录 `resume_stage` 与断点工件）、`CANCELLING`（原子撤销未领取子作业、通知 Supervisor 物理停容器、记录用户选择的沙箱保留或释放策略，待容器确认销毁后转 `CANCELLED`，FR-22/25）。
- [ ] **断点恢复与脏文件清理（`orchestrator` / `storage`）**：实现 `RecoveryCoordinator`：服务/Worker 重启时扫描孤儿临时工件并清理；按 `operation_id` 核对已提交工件哈希——已完成步骤自动续跑，中间态模糊或工件受损转为 `WAITING_USER(recovery_uncertain)` 并附带现场证据（ADR-06，FR-24）。
- [ ] **执行阻塞回流与 HITL 审批桥接（`orchestrator`）**：实现执行失败/阻塞证据打包回流 `ResearchAgent` 触发有界补充研究（受迭代上限约束 FR-23）；实现 `ApprovalBridge` 将 Part 3 的越界/审批请求映射为 `WAITING_USER(plan_change)` 并在用户决议后唤醒。
- [ ] **重跑、克隆、设置与沙箱管理接口（`api`）**：实现一键重跑（新建独立 `Run` 保留历次差异 FR-29）、任务克隆（FR-30）、双模型配置与默认配额持久化（FR-26，API Key 仅存宿主机且响应掩码）、沙箱查询与停止/释放指令写入。
- [ ] **历史事件分页与 SSE 游标补拉（`api`）**：支持长历史事件分页接口（SRS 7.2）与 SSE `Last-Event-ID` / `after_seq` 增量补拉（FR-31）。

### 跨部分配合
- **配合 Part 1**：联调历史分页、SSE 断线补拉、HITL 审批提交、设置读写、成本账单展示与重跑对比数据。
- **配合 Part 3**：将 `BudgetLedger` 注入 `ModelAdapter` / 检索器，将 `ApprovalBridge` 注入 Codex App Server 与 `PolicyGuard`。
- **配合 Part 4**：与 `Resource Supervisor` 联调 `jobs.lease_expires_at` 过期接管、`CANCELLING -> CANCELLED` 状态协同、以及单机并发配额（默认并发 1、超额排队）与清理记录落盘。

### 阶段验收
- SQLite WAL 多进程（API + Worker + Supervisor）并发压测无锁超时失败；
- 预算超额自动熔断、取消态乐观锁防旧 Worker 覆盖、强杀 Worker 后重启断点对齐全部通过自动化测试。

---

## M3｜远程鉴权、文档收口与 CI 门禁升级

### 阶段目标
补齐远程多端接入安全与性能收口，完善后端测试与 CI 自动化门禁。

### 实施清单
- [ ] **远程接入鉴权与 CORS（`api`）**：实现面向浏览器插件与远程 HTTPS 反向代理的 Bearer Token 鉴权中间件及本地安全默认配置。
- [ ] **CI 与自动化验证升级（`api` / `domain`）**：在 `.github/workflows/ci.yml` 补充后端 `pytest` 纯单测、OpenAPI 契约漂移校验与代码检查。
- [ ] **正式文档收口（`api` / `orchestrator`）**：同步更新 [API 契约](../api.md)、[系统架构](../architecture.md) 与 [开发指南](../development.md)（含三进程启动命令）。

### 跨部分配合
- **配合 Part 1**：联调 `apps/extension` 与 `apps/tauri` 远程鉴权接入。
- **配合 Part 4**：整合三进程启动配置与 E2E 回归环境验证。

### 阶段验收
- 后端单测与契约测试在 CI 全绿；API 文档与实际 OpenAPI 100% 一致。
