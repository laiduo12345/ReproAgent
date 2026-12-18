# Part 3 TODO｜Agent 运行时、上下文工程与 MCP 工具网关

- **独占目录**：`backend/src/reproagent/application/agents/`、`infrastructure/agent/`、`infrastructure/mcp/`、`infrastructure/search/`
- **提交 Scope**：`agent`、`codex`、`mcp`、`gateway`、`search`（遵守[代码协作规范](../contributing.md)）
- **参考实现**：OpenAI Codex (`openai/codex`) App Server（JSON-RPC 2.0 `Thread/Turn/Item` + 双向 Approval）、Claude Code / SWE-agent ACI 分层记忆、FastMCP + OWASP LLM01 防护
- **基线依据**：[架构分工与模块契约](../work-division-and-contracts.md) · [Assignment 2（第 2.4–2.5 节、CHG-05/08/09/10）](../reference/assignment2/assignment2.md) · [ReproAgent SRS](../reference/srs/ReproAgent_SRS.pdf)

---

## Agent 自主性重构 TODO

以下 Phase 对应[多轮工具调用](../architecture.md#多轮工具调用)的重构顺序，与下方 M0–M3 课程里程碑分开跟踪。

- [x] **Phase 1 · OpenAI 兼容 API 优先**。通用 `AgentLoop`、流式工具调用、逐轮计量与双角色集成测试已完成。Codex CLI 保留现有流程。
- [x] **Phase 2 · 优先使用免 Key 来源**。研究流程接入 `AgentLoop`，保留 GitHub Issues 和 Stack Exchange（Stack Overflow），新增 PyPI JSON API 查询包版本与依赖。
- [x] **Phase 2 · 接入 Brave Search**。通过宿主环境变量 `REPROAGENT_BRAVE_API_KEY` 配置，优先来源证据不足时才补充搜索。验证证据充足时不发出额外请求，未配置或服务失败时仍能使用前三种来源和公开 HTTPS 链接抓取。各来源共用隐私检查和请求预算。
- [x] **Phase 2 · 自主研究和方案重审**。澄清、初研、反馈补研和失败分析共用只读研究工具。按运行汇总脱敏诊断，由模型判断是否补研。完整修订以新草稿提交，展示差异并重新确认。
- [ ] **Phase 3 · 放宽修复沙箱的 `exec_cmd`**。执行流程接入 `AgentLoop`，在断网、无凭据、无 Oracle 的修复容器内默认放行非黑名单命令，包括 `python -c`。同步调整网关与逐条审批逻辑，保留越界扩权审批。
- [ ] **Phase 3 · 验证隔离边界**。拒绝提权、联网、环境探测和容器控制命令。验证解释器与子进程同样受只读根文件系统、`writable_paths`、测试目录保护、资源限额和硬超时约束。
- [ ] **后续独立任务 · Codex 原生 MCP 桥接**。复用任务内线程，替换单文件新增限制，保持宿主隔离和沙箱审批。API 路径可独立验收。

---

## M0｜Codex / LLM 接入 PoC 与 MCP 骨架

### 阶段目标
验证 OpenAI Codex App Server 联通性与双引擎抽象，搭建 FastMCP 双服务骨架，锁定 Agent 与编排器/沙箱的接口契约。

### 实施清单
- [ ] **Codex App Server PoC（`codex`）**：实现 `CodexAppServerClient` 最小原型，验证 `stdio` JSON-RPC 2.0 建连、`thread/start`、`turn/start`、`item/*` 事件监听与 `requestApproval` 回调挂接。
- [ ] **双引擎模型适配抽象（`agent`）**。在 `infrastructure/agent/` 设计 `AgentBackendAdapter` 与 `ModelAdapter`，优先使用 OpenAI 兼容 API 的 Function Calling，保留 Codex App Server 适配层，支持双 Agent 独立配置（FR-26）。凭据严格留存宿主机控制平面（FR-33）。
- [ ] **FastMCP 双工具服务骨架（`mcp`）**：拆分搭建物理隔离的两个 MCP 服务定义——`research-mcp`（仅只读网络与工件读取）与 `execution-mcp`（仅受控沙箱读写与命令执行）。
- [ ] **契约评审与本地测试夹具（`agent`）**：评审 Part 2 的 `domain/ports.py`（`ResearchRunner`、`ExecutionRunner`、`BudgetLedger`、`ArtifactStore`、`ApprovalBridge`）与 Part 4 的 `SandboxProvider` 原语；搭建本地目录 `FakeSandbox` 供无 Docker 单测。

### 跨部分配合
- **依赖 Part 2**：评审并消费 `domain/models.py` 与 `domain/ports.py`（契约 B）。
- **依赖 Part 4**：评审 `SandboxProvider` 原子操作签名（契约 C：`exec_cmd`、`read_file`、`write_file`/`apply_patch`、`list_files`、`export_diff`），确立严禁直接导入 Docker SDK 的边界。
- **解耦方式**：M0/M1 前半段使用本地 `FakeSandbox` 与固定网页 Fixture 独立迭代 Prompt 和工具链路。

### 阶段验收
- Codex App Server 或 OpenAI-compatible 兼容路径可稳定完成一次带 MCP 工具调用的最小回合；
- FastMCP `research-mcp` 与 `execution-mcp` 工具清单和 Schema 单元测试通过。

---

## M1｜双智能体核心流程与基础安全网关（单案闭环）

### 阶段目标
打通 `ResearchAgent`（澄清 → 基础检索 → 方案包与 Oracle 草案）与 `ExecutionAgent`（批准范围内受控修补）主流程，接入 Part 2 Worker 与 Part 4 真实沙箱，跑通 `pandas CSV Int64` 案例。

### 实施清单
- [ ] **ResearchAgent 澄清与目标卡片抽取（`agent`）**：解析用户输入、附件与网页文本，主动追问缺失前提（FR-09），结构化输出/更新 `GoalCard` 草稿（每项事实标注 `confirmed/inferred/unknown` 与来源引用 FR-04），并识别用户的明确文字确认意图交回编排器（SRS 7.1）。
- [ ] **外部网页与社区基础检索（`search`）**：实现基础网页抓取与 GitHub Issues / Stack Overflow / 文档正文解析，保留原始 URL、抓取时间与摘录出处（FR-02/05/06）。
- [ ] **ResearchAgent 方案提炼与 Oracle 草案（`agent`）**：围绕锁定 `GoalCardVersion` 执行有界 ReAct 检索，提炼 `CandidateSolution`（含操作步骤、前提与出处 FR-07），并结合目标验收标准生成可执行的 `VerificationOracle` 测试脚本草案与 `IssuePackage` 草稿。
- [ ] **ExecutionAgent 受控修补循环（`agent`）**：接收冻结 `IssuePackageVersion` 与基线后沙箱工作区，仅在允许修改目录内安装依赖、应用代码补丁、运行局部检查并提交代码变更快照（FR-18）；严禁修改测试/Oracle 路径。
- [ ] **基础 ContextBuilder 与工件下沉（`agent`）**：组装精简工作记忆（角色指令 + 锁定目标/方案摘要 + 当前步骤 + 最近失败断言）；命令输出/Diff 超阈值自动写入 Part 2 `ArtifactStore`，模型仅接收头尾摘要 + `artifact_id` 及 `read_artifact_slice` 工具（CHG-10）。
- [ ] **基础 ToolGateway 与 PolicyGuard（`gateway`）**：拦截所有 MCP 工具调用，按角色强制隔离读写权限，规范化校验工作区路径白名单，并输出工具调用审计事件至 Part 2 Event Stream。

### 跨部分配合
- **对接 Part 2**：实现 `ResearchRunner` 与 `ExecutionRunner` 协议并注册至 Worker；通过事件回调实时上抛对话流、检索日志与命令进度；严禁直接写任务主状态表。
- **对接 Part 4**：`execution-mcp` 底层经由 `ToolGateway -> PolicyGuard -> DockerSandboxProvider` 执行，验证 `pandas CSV Int64` 样例中代码修补与 Diff 导出格式与 `IndependentVerifier` 完全匹配。
- **联合验收节点**：参与四方 M1 端到端 Demo，验证从原始报错到生成可执行 `VerificationOracle` 并完成修复的全自动流程。

### 阶段验收
- `ResearchAgent` 能针对 `pandas CSV Int64` 在 2~3 轮内产出合法 `GoalCard`、`IssuePackage` 与可执行 pytest/脚本断言；
- `ExecutionAgent` 在真实 Docker 沙箱中完成补丁并通过 Part 4 独立验证。

---

## M2｜安全纵深防御、双模式去重与预算/审批联动

### 阶段目标
全面加固 `PolicyGuard` 与提示词注入防护，补齐多源去重、双研究模式、阻塞补充研究、上下文压缩及预算/审批全链路联动。

### 实施清单
- [ ] **PolicyGuard 全量逐调用鉴权（`gateway`）**：落实四道实时闸门（FR-32）——① 核验任务状态与作业租约有效性（已暂停/取消立即拒绝）；② 角色能力矩阵校验；③ 路径穿越（`../`/符号链接）与测试/Oracle 目录只读保护；④ 高危命令（提权、破坏性删除、环境变量/凭据窃取）与未授权外网请求拦截。
- [ ] **OWASP LLM01 间接提示词注入防护（`agent` / `search`）**：所有外部网页、Issue 评论与第三方 README 强制包裹不可信数据边界标记，禁止网页文本直接驱动工具授权。
- [ ] **多源检索、语义去重与双研究模式（`agent` / `search`）**：完善 GitHub / Stack Exchange / 官方文档检索与失败降级提示（FR-06）；实现近义方案合并去重并保留差异与出处（FR-08）；完整支持 `specified`（锁定核心方案，改动须先确认）与 `auto_discover` 双模式（FR-10），并显式区分外部引用方案与 Agent 衍生方案及推导依据（SRS 7.4）。
- [ ] **执行阻塞有界补充研究（`agent`）**：消费 Part 2 回流的结构化阻塞证据，在剩余迭代与预算上限内开展补充检索或发起向用户追问（FR-23）。
- [ ] **上下文自动压缩与预算/审批联动（`agent` / `codex`）**：实现多轮长任务自动 Context Compaction；在每次 LLM 与检索调用前对接 Part 2 `BudgetLedger.reserve`，结束后回报真实 Token/耗时 `settle`（FR-27/28）；将 Codex `requestApproval` 与 `ExecutionAgent` 越界变更完整桥接至 Part 2 `ApprovalBridge`。
- [ ] **双 Agent 独立模型配置与连通性测试（`agent`）**：支持从 Part 2 Settings 读取 Research 与 Execution 两套独立模型/Endpoint/API Key（FR-26），提供 UI-06 连通性测试方法，并校验外发数据前已获用户确认（FR-33）。

### 跨部分配合
- **配合 Part 2**：联调 `BudgetLedger` 预留熔断、`ApprovalBridge` 挂起与唤醒、执行阻塞回流状态跃迁、以及双模型设置热生效。
- **配合 Part 1**：确认事实等级、候选方案出处/推导标注、以及审批卡片摘要字段可直接被 UI 渲染。
- **配合 Part 4**：联合执行 M2 安全对抗演练（路径穿越拦截、企图改测试断言拦截、恶意网页注入拦截、双模型切换实测）。

### 阶段验收
- `PolicyGuard` 单测覆盖全部越权与注入攻击向量，拦截率 100%；
- 预算超额即时停止后续 LLM/检索调用，API Key 绝不出现在容器环境或日志工件中。

---

## M3｜多案例调优与可靠性收口

### 阶段目标
围绕多类代表性本地小故障打磨 Agent 稳定性与成本效率，补齐测试与文档。

### 实施清单
- [ ] **多案例 Prompt 与工具链调优（`agent`）**：针对 `NumPy/OpenCV` 依赖冲突、`pandas CSV`、编码/配置加载异常等 3+ 真实案例调优澄清问题质量、Oracle 草案可执行率与补丁收敛步数。
- [ ] **模型热切换与计量核验（`agent`）**：通过真实任务验证 Research/Execution 模型独立切换生效，核对 Token 计量与估算账单精度（SRS 7.7）。
- [ ] **单测与日志清理（`agent` / `gateway`）**：补齐离线 Mock 单测（纳入 CI），清理冗余调试输出。

### 跨部分配合
- **配合 Part 4**：支撑全量端到端基准评测，分析失败案例归因（区分检索不足、补丁失败或 Oracle 不合理）。

### 阶段验收
- 黄金案例集中 Research → Execution 端到端产出稳定，离线单元测试在 CI 全绿。
