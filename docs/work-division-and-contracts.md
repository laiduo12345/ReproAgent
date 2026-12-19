# 架构分工与模块契约

本文档将 ReproAgent 的研发工作划分为 4 个职责清晰、可并行推进的部分，并约定模块间的接口契约与协作边界。

- 需求基线：[ReproAgent SRS](reference/srs/ReproAgent_SRS.pdf) · [SRS 模型图](reference/srs/ReproAgent_SRS_models/)
- 系统设计基线：[Assignment 2 系统设计](reference/assignment2/assignment2.md)（含架构图与 UI-01~UI-09 原型）
- 一致性规则：两份基线存在演化差异时，以 `Assignment 2` 的修订日志（CHG-01~CHG-10）和架构决策（ADR-01~ADR-06）为准；细粒度非功能指标与用例细节以 `SRS` 为准。

---

## 1. 基线一致的核心约束

所有模块实现必须严格对齐以下既定设计，不得偏离：

1. **首版范围与部署形态（ADR-01 / ADR-02）**：单机三进程模块化单体（`API`、`Worker`、`Resource Supervisor`），共享 `SQLite (WAL)` 与本地工件库 `var/`；服务端运行于 Linux / WSL + Docker，首版聚焦范围明确、可独立验证的 Python CPU 问题（依赖冲突、配置/启动、局部运行与数据处理异常）。
2. **两阶段版本化人工确认（ADR-03 / FR-11 / FR-12）**：
   - 门禁 1（目标确认）：用户点击确认按钮或**在对话中明确文字确认**具有同等效力，固化不可变 `GoalCardVersion`（含事实等级 `confirmed/inferred/unknown` 与来源引用）及 `Confirmation` 后才可进入研究。
   - 门禁 2（方案确认）：用户勾选候选方案并审阅环境、冻结判据、权限范围与预算后，固化不可变 `IssuePackageVersion`（带 `content_hash`）才可进入执行。
   - 已确认方案可以在原授权内追加缺失的公开材料。研究端登记来源与不可变工件，Worker 核对旧输入及原条件并保留来源运行，验证端在新副本重建基线。自动追加不能更换已确认候选、验收判据、目标、权限或预算。具体字段见[公开材料契约](api.md#公开材料)。
   - 支持**指定方案验证**（修改核心方法须重新确认）与**多方案自动探索**两种模式（FR-10），候选方案须区分外部出处提炼与 Agent 推导依据。
3. **隔离复现与独立只读验证（ADR-04 / ADR-05 / FR-16~FR-19）**：
   - 先复现并冻结 `BaselineExperiment`；同批选定方案从同一基线克隆独立沙箱副本执行，受主机资源与配额约束（默认并发 `1`，超额排队）。
   - `VerificationOracle` 在执行前冻结并计算 `bundle_hash`，由独立 `Verifier` 在**全新验证容器**中以**只读方式**挂载评测，分别给出**环境准备、原始故障复现、独立验证**三段式结论，并明确 `VERIFIED_CONDITIONAL` 的适用条件与未验证边界。
4. **安全、预算与恢复（ADR-06 / FR-22~FR-33）**：
   - 工具调用经 `ToolGateway + PolicyGuard` 逐次核验租约、白名单路径与网络策略；API 凭据仅存宿主机控制平面，首次外发数据前向用户提示。
   - 预算覆盖**搜索轮次、迭代上限、执行时限与 Token/费用**，调用前原子预留、调用后结算，超额自动熔断转 `WAITING_USER(budget_exhausted)`；账单区分模型、检索、计算资源的实际值与预估值，耗时区分环境下载与本地调度。
   - 任务完成或取消后按策略释放或按 TTL 保留本地沙箱，由独立 `Resource Supervisor` 兜底回收超时/失控容器并记录清理日志；过期文件清理后仍保留报告元数据与归档摘要。
   - 前端长历史事件支持分页加载，实时同步与刷新/断线恢复采用 **SSE 游标增量补拉 + 客户端幂等去重**（FR-31）。

---

## 2. 四部分划分、目录归属与工程参照

```mermaid
flowchart LR
    P1["Part 1<br/>交互工作台与多端接入<br/>apps/web, extension, tauri"]
    P2["Part 2<br/>领域核心与控制平面<br/>domain, api, application, storage, worker"]
    P3["Part 3<br/>Agent 运行时与 MCP 网关<br/>agents, agent, mcp, search"]
    P4["Part 4<br/>沙箱、独立验证与守护<br/>sandbox, verification, supervisor, e2e"]

    P1 <-->|"契约 A: OpenAPI + SSE"| P2
    P2 <-->|"契约 B: Runner / Budget / Artifact"| P3
    P3 -->|"契约 C: ToolGateway -> Sandbox"| P4
    P2 <-->|"契约 D: Verify / Report / SQLite 租约"| P4
```

| 划分 | 职责定位 | 独占目录 | 核心需求覆盖 | 工程实现参照 | 分阶段 TODO |
| --- | --- | --- | --- | --- | --- |
| **Part 1** | 交互工作台与多端接入 | `apps/web/`<br>`apps/extension/`<br>`apps/tauri/` | FR-01~03, 11, 21~22, 25~26, 29~31, 33 | `VoltAgent/awesome-design-md`（`DESIGN.md` 规范）、`nextlevelbuilder/ui-ux-pro-max-skill`（可用性与视觉准则）、OpenAPI-TS + MSW | [Part 1 TODO](todos/part1-frontend.md) |
| **Part 2** | 领域核心、任务编排与控制平面 | `backend/src/reproagent/domain/`<br>`backend/src/reproagent/api/`<br>`backend/src/reproagent/application/`（编排/账本/恢复）<br>`backend/src/reproagent/infrastructure/storage/`<br>`backend/src/reproagent/worker/` | FR-04, 11~12, 21~24, 27~31 | OpenHands Event Stream（Append-only 事件流）、确定性 FSM + 乐观锁、SQLite WAL + `BEGIN IMMEDIATE` 租约队列、原子文件发布 | [Part 2 TODO](todos/part2-orchestration.md) |
| **Part 3** | Agent 运行时、上下文与 MCP 工具网关 | `backend/src/reproagent/application/agents/`<br>`backend/src/reproagent/infrastructure/agent/`<br>`backend/src/reproagent/infrastructure/mcp/`<br>`backend/src/reproagent/infrastructure/search/` | FR-04~10, 18, 23, 26, 32~33 | OpenAI 兼容 Chat Completions API 与工具调用、Claude Code / SWE-agent ACI 分层记忆、FastMCP + OWASP LLM01 | [Part 3 TODO](todos/part3-agent-mcp.md) |
| **Part 4** | 沙箱运行时、独立验证、资源守护与评测 | `backend/src/reproagent/infrastructure/sandbox/`<br>`backend/src/reproagent/application/verification/`<br>`backend/src/reproagent/supervisor/`<br>`tests/e2e_cases/` | FR-13~17, 19~20, 22, 25, 29~30 | SWE-ReX 沙箱抽象、NIST SP 800-190 容器安全规范、SWE-bench Harness & ACM SIGSIM-PADS 独立工件复现 | [Part 4 TODO](todos/part4-sandbox-verifier.md) |

### 各部分核心交付内容

- **Part 1（交互工作台与多端接入）**：
  - 沉淀 `apps/web/DESIGN.md`（严格对齐 `UI-01~UI-09` 的冷静工程风与语义状态色，落实 4.5:1 对比度与键盘导航）；
  - 实现 6 大 Web 核心页面（Dashboard、Task Chat & Goal Card、Research Workspace、Execution Monitor、Verification Report、Resources & Model Settings）及 HITL 决策弹窗、历史事件分页 + SSE 断线补拉去重、首次外发提示；
  - `apps/extension` 提供 Chrome、Edge 共用的 MV3 弹窗。编辑提示词、网址和可选摘录后仅新建任务。`apps/tauri` 为 Windows 与 Android 提供服务器选择和文件交互，加载服务器发布的完整工作台。
- **Part 2（领域核心、任务编排与控制平面）**：
  - 维护 `domain/` 不可变版本实体、任务主状态（含 `waiting_reason`）与三维正交状态（Run 状态、Sandbox 状态、5 种 `VerificationVerdict`）；
  - 实现纯函数状态机 + 乐观锁 `commit_transition(expected_revision)`、两阶段版本/哈希绑定校验、四维预算预留与账单统计、基于 `operation_id` 的断点恢复协调；
  - 实现 SQLite WAL 仓储/作业队列表与 `ArtifactStore`（临时写入 → SHA-256 → `os.replace` 原子发布 → 写库索引）；
  - 提供完整 FastAPI REST、SSE 增量流与独立 `worker` 消费/心跳进程。
- **Part 3（Agent 运行时、上下文与 MCP 工具网关）**：
  - 统一通过 OpenAI 兼容 API 调用模型，支持双 Agent 独立配置（FR-26），凭据严格留存宿主机；
  - 实现 `ResearchAgent`（澄清对话 → 目标卡片 → 多轮检索/去重 → 方案包与 Oracle 草案，以及执行阻塞后的有界补充研究 FR-23）与 `ExecutionAgent`（批准范围内受控修补，越界挂起人工确认）；
  - 实现 `ContextBuilder` 分层记忆与长日志工件下沉（模型仅持摘要与 `artifact_id`，按需切片查阅）；
  - 本地 `ToolExecutor` 与对外 FastMCP 接口共用角色工具实现和 `PolicyGuard`，逐次鉴权并隔离外部不可信文本。
- **Part 4（沙箱运行时、独立验证、资源守护与评测）**：
  - 定义统一 `SandboxProvider` 抽象（FR-15）并实现`DockerSandboxProvider`（主机资源体检、最小安装能力、实验期受控包源与断网独立验证、快照克隆与 Diff 提取、CPU/RAM 采样、依赖缓存）；
  - 实现 `BaselineRunner`、`OracleFreezer`、`IndependentVerifier`（全新只读容器评测 + 防篡改哈希复核 + 5 态裁决）与 `ReportBuilder` / `ReproductionPackager`（输出脱敏 `RunManifest` 与一键复现包 `.zip`）；
  - 实现独立 `supervisor` 进程，带外轮询租约/取消/TTL，兜底强杀失控或过期容器；
  - 维护 [pandas CSV Int64](development.md#pandas-csv-int64-黄金案例)、[NumPy/OpenCV 依赖冲突与 GBK 文件读取](development.md#m2-依赖兼容与编码黄金案例)三类黄金案例及安全对抗/崩溃恢复 E2E 测试集。

---

## 3. 五大核心契约与依赖边界

### 契约 A：前后端通信（Part 1 ↔ Part 2）

- API 统一验证[实例会话](api.md#实例访问)。Web 与两端 WebView 的操作权限相同。扩展用单独的短期凭据创建任务、核对回执。所有客户端遵守同一外发、预算和确认规则。
- 载体：[API 契约](api.md) 与 FastAPI 自动导出的 `openapi.json`（Part 1 用 `openapi-typescript` 生成类型）。
- 实时与分页约定：
  - 历史操作以任务、运行和冻结引用定位。重跑校验当前授权、输入完整性及任务余额，按命令编号只创建一个新 Run。克隆直接复制可用用户输入并回读来源，新任务仍需审阅目标。两者均不改写历史运行，见 [重跑和克隆](api.md#重跑和克隆)。
  - 历史事件支持分页查询（`GET /api/tasks/{id}/events?cursor=...&limit=...`）；
  - 实时流（`GET /api/tasks/{id}/events/stream`）采用统一信封 `{event_id, seq, task_id, run_id?, type, timestamp, payload}`，支持 `Last-Event-ID` / `after_seq` 补拉与客户端按 `event_id` 幂等去重。
  - 历史分页和 SSE 共享首轮核心 `TaskEvent` 类型，按 `type` 区分 `payload`。目标、方案草案和报告更新事件携带引用，前端收到通知后通过 REST 读取详情。
  - 执行器和验证器通过 `RunnerEvent.activity` 提供公开操作事实。Worker 绑定运行阶段及方案尝试，把可选的 `ExecutionActivity` 随系统日志持久化。Web 按运行、分组和步骤编号重建进度，保留原始日志，并在报告发布后按尝试关联证据。字段见[历史分页和 SSE](api.md#历史分页和-sse)。
  - Web 预分配提交编号并乐观写入消息，回执按编号合并。任务流通过 `clarifications=true` 另收命名事件 `clarification`，按轮次快照和增量渲染，详见 [历史分页和 SSE](api.md#历史分页和-sse)。
- 并行方式：Part 1 基于 MSW 模拟 REST 与 SSE，独立完成全部页面开发。

- 浏览器用 IndexedDB 按实例、任务和页面保存草稿、原始文件与暂存回执，发送成功后清除。用户可单独移除或重传失败项。确认目标时服务端按确认编号快照实验输入，Worker 只读取对应版本，旧任务按确认时间回溯。
- 研究恢复绑定失败作业、当前目标和任务修订。Worker 保留已用预算，按有效断点继续。前端可用 `/research/jobs/{job_id}/retry` 重试，或用 `/research/versions/{version}/revalidate` 校验旧方案并重新审阅。
- 研究对话使用 `/research/messages`。左栏接收当前作业的进度和回复，右栏独立保存浏览、引用与执行选择。步骤、前提、执行环境、权限或 Oracle 变化后须重新勾选。旧版仅供查看，执行确认始终校验当前草稿。
- 主动补研通过 `POST /api/tasks/{id}/research/feedback` 绑定任务修订、冻结目标与当前草稿或追问作业。Part 2 负责回执、作业、历史版本和任务总账，Part 3 消费旧稿、反馈与保留候选，Part 1 通过 `GET /api/tasks/{id}/research/versions` 回读正式选择。每次换版须重新审阅。

### 契约 B：编排器与智能体运行时（Part 2 ↔ Part 3）

九个异步端口与失败类型定义在 [ports.py](../backend/src/reproagent/domain/ports.py)。`RunContext` 提供任务 ID、运行 ID 和事件回调。编排器拥有任务状态和事件持久化。

- `ResearchRunner` 的 `clarify`、`research`、`research_blocker` 分别返回事实更新、研究草案和补充研究结果。`ExecutionRunner.run_attempt` 接收正式方案包与已分配工作区的单次尝试，返回尝试结果及可选的阻塞证据。OpenAI 兼容研究路径按运行汇总失败阶段及脱敏诊断。Part 2 保留运行与已确认版本，Part 3 决定是否补研，Part 1 对照 `base_version` 和 `source_run_id` 展示修订并重新请求确认。
- 供应商、模型和角色默认值统一存入 settings，密钥只在宿主机凭据库或环境变量中。任务按角色保存选择和授权，选择版本与任务修订独立。API 与 Worker 在轮次开始时固定客户端和费率，领取作业及发出请求前校验授权。Web 消费 `model.changed`，按调用快照展示账单。点击获取列表或测试连接时直接执行一次。两项操作均不携带任务内容，也不改变任务授权。
- 真实模式提交即建单，按选定模型记录外发范围与每任务请求上限。API 和 Worker 在每次模型回合、导入或资料请求前共用 SQLite 原子扣减。真实 Worker 仅领取已授权且范围匹配的作业。外发额度不足时，任务页通过 `budget_exhausted` 审批中的 `request_budget` 展示已用次数、原上限和最低新上限。确认追加时只提交新的 `request_limit`，不改变检索、迭代、时间、Token 或费用预算。任务预算账本与请求次数分开核算，Run 之前的预留使用空 run_id。按任务、运行及 operation_id 去重，未结算预留占用额度。
- `BudgetLedger.reserve` 按操作 ID 预留预算，`settle` 按预留 ID 结算，预算耗尽时抛出 `BudgetExceeded`。时间统一用毫秒，金额用美元百万分之一整数。
- 单轮分类保留 `run(prompt)`。多轮调用使用 `complete(messages, tools=..., tool_choice=...)`，每次请求分别通过 `JobTurns`、`MeteredModel` 和 `TaskModel` 校验并计量。流式与非流式响应都返回 `AgentTurn`，携带完成原因和可用的 Token 分项。每个 `ToolCall` 用 ID 匹配工具结果。上下文管理器负责配对修复、预览、折叠、归档和交接摘要。归档计入任务记录额度，仅候选证据进入验证与重演。
- [多轮运行时](architecture.md#多轮工具调用)在模型请求和每次工具调用前检查任务与租约。研究和自主修复均按模型决策计步。自主修复中，每批最多 8 个工具。终结工具必须单独提交，校验失败时返回结构化错误。自主修复仅在完成 `prepare_repair` 后绑定 `RepairPolicy`，范围内无需逐条审批。其他循环须绑定 `ToolReview` 才能调用写入和命令工具。
- `ArtifactStore.publish` 接收字节流并返回带 SHA-256 与大小的 `ArtifactRef`。`read_slice` 采用从零开始、终点不含的区间，单位为字节或行。完整文件可通过 `iter_bytes` 流式读取，也可用 `verify_integrity` 核对工件摘要。
- `ApprovalBridge.request_approval` 通过稳定的请求 ID 获取人工决定。SQLiteApprovalBridge 将审批与任务、作业上下文及版本绑定，按命令 ID 保存重试结果。预算与不确定恢复决议使用同一审批入口。超出已确认方案的预算或执行边界时，编排器撤销原作业并保存 `WAITING_USER(plan_change)` 审批。桥接端口抛出 `ApprovalRevisionRequired`，调用方应结束当前回合。用户要求换版后，重新确认目标或资料包才会提交新作业。
- 需要单次审批的沙箱操作经用户允许后，由 `claim_operation` 核对租约、任务版本、授权和请求内容并原子领取，实际动作只通过候选沙箱的工具网关提交。`record_result` 保存结果摘要。已领取但没有完整发布断点时按不确定恢复处理。模型计时在人工等待前结束，任务执行总时限继续生效。

### 契约 C：工具网关与沙箱运行时（Part 3 ↔ Part 4）

- `execution-mcp` 通过 `ToolGateway` 和 `PolicyGuard` 检查权限。`list_files` 返回 `path` 和 `writable`，`read_file` 按字节切片，`grep_files` 在容器内限时搜索文本。`edit_file` 默认要求唯一精确匹配，`replace_all` 可替换全部。`write_file`、`edit_file` 和 `apply_patch` 共用保护路径拒绝和越界换版流程。
- `exec_cmd` 按 argv 执行。仅在未挂载 Oracle 的隔离实验中允许自主命令。实验策略启用时，`set_variable` 只接受审阅过的变量，`reset_environment` 回收当前候选并从基线重建，保留原有下载和时间限制。每条命令的标准输出和错误流写入同一工件，工具返回日志编号、退出码、输出预览及截断标记。授权实验可用 `run_shell` 运行管道，命令超时终止进程组并返回 124。完整日志受任务记录总预算限制，本次尝试可用 `read_log_slice` 回读。
- Worker、Verifier 和 Supervisor 使用同一端口的生命周期能力，包括创建、断网、快照与克隆、只读挂载、资源采样、停止与销毁。Agent 和 MCP 工具通过前述原语接入。

### 契约 D：执行调度、验证与带外守护（Part 2 ↔ Part 4）

- API 启动时将单机并发上限写入 SQLite 的 `settings` 表（键名 `sandbox_capacity`，默认 1）。Worker 在领取作业的同一写事务内为 `execute` 保留名额，跨 Worker 和外发授权范围合计。无容器的预留随租约失效而释放，存活的孤儿容器继续占用名额和资源。创建容器前在同一写事务核对任务、运行、作业、当前租约持有者及剩余配额，再写入 `CREATING`。研究作业可独立领取。
- 研究 Agent 提交依赖需求与准备期访问域名。用户确认后，Worker 按镜像与依赖授权分别准备环境。新任务显式确认 `ExperimentPolicy` 后，`open_experiment` 启动容器内 root，包网关仅接收已授权的索引与二进制包请求。执行 Agent 通过 `finish_environment` 冻结原始版本，`finish_attempt` 允许仅修改环境或项目，二者均无变化时拒绝。控制面持有文件和摘要，打包器核验后导出。
- 同批候选按确认顺序从冻结的基线快照克隆，分别记录 `attempt_id`、`sandbox_id`、补丁摘要及验证结果。`verify_attempt` 按分配的沙箱 ID 向提供方获取工作区快照，自主修复使用与环境锁和可选 Git 补丁绑定的已封存快照，销毁候选容器后再启动独立验证容器。每个容器使用私有的可写工作区和依赖目录，缓存只包含执行用户代码前的离线安装产物。
- `VerificationRunner.run_baseline` 在无法进入修复阶段时返回终止裁决，此时可以没有 `SolutionAttempt`。`verify_attempt` 产出环境准备、基线复现、修复验证三个阶段的结果及适用边界。
- 方案包的 `observed_behavior` 保留用户描述。`reproduction_steps` 逐项提供命令，按 POSIX 引号规则拆分参数并直接执行。真实 Worker 在首个非零退出步骤停止。全部成功时使用最后一步，以支持退出码为零的错误结果。研究阶段保留空的 `failure_assertions`。执行阶段由 Execution 模型比较实际现象和预期，选出能表明故障存在的输出流和片段。验证器绑定触发步骤与退出码，释放首次沙箱，按镜像摘要和原始输入在新沙箱中重跑。只有同一断言再次成立才保存快照，冻结该次运行的故障特征和两份证据引用。已确认的方案包及其摘要保持不变。
- 每个候选在新容器中执行修复断言，再重跑截至故障步骤的命令。只有断言全部通过、命令成功且对应流中不再出现冻结片段时才验证通过。复现包在离线重演时核对原始命令日志摘要、冻结特征和独立断言。模型不参与重演或修改已批准的判据。
- 冻结包仅含一个 Python 文件时，该文件即为 Oracle 入口。多文件包须在根目录提供 `verification.json`，例如 `{"schema_version":1,"script":"checks.py","inputs":["sample.csv"]}`。路径相对包根目录，`inputs` 中的冻结文件在复现前复制到基线工作区。验证器以只读方式挂载 Oracle，并在每次执行入口前后复核文件摘要。
- 新方案的 Oracle 入口仅接收 `fix`，向标准输出写入形如 `{"assertions":[{"id":"id_dtype","passed":true}]}` 的 JSON 对象，逐项报告 `acceptance_assertions` 和 `regression_assertions`。旧方案和离线案例中的非空 `failure_assertions` 仍由 `baseline` 入口逐项报告，通过表示原始故障存在。每个批准的 ID 在对应阶段恰好出现一次，可附字符串 `expected` 和 `observed`。全部通过退出 0，有断言失败退出 1。报告与批准的断言或退出码不符时，裁决为 `INCONCLUSIVE`。
- `ReportBuilder.build_report` 与 `ReproductionPackager.build_package` 分别返回已发布的结构化报告和复现压缩包引用。打包输入包含 `RunManifest` 及对应报告的工件引用。
- `report.json` 保留所有候选的补丁引用、三阶段结果、逐项断言与原始日志引用。ZIP 按摘要收录这些工件，`changes.patch` 对应主裁决的候选。脱敏的 `run-manifest.json` 只投影镜像和依赖描述、补丁及 Oracle 摘要、固定重演命令与适用边界。真实 Worker 将解释器路径与版本、解析出的包版本、wheel 和摘要写入 ZIP。目标机器需预先备好相同 ID 的 Docker 镜像。无可重演裁决的运行可以导出证据包。见[报告和复现包验收](development.md#报告和复现包验收)。
- SQLite 共享表承载 `jobs` 租约、心跳，`sandboxes` 生命周期、TTL 和取消标记。`Resource Supervisor` 通过 SQLite 状态和沙箱端口带外协调。

首版迁移的共享字段见 [SQLite Schema](../backend/src/reproagent/infrastructure/storage/migrations/0001_initial.sql)。SQLite 中的时间字段统一使用 UTC Unix 毫秒。

| 对象 | 字段含义与写入方 |
|---|---|
| `jobs` | 编排器以 `QUEUED` 入队。Worker 领取时将状态改为 `RUNNING` 并同时写入 `worker_id` 和 `lease_expires_at`，续租只推进同一持有者的截止时间。Supervisor 扫描过期租约。重新排队或进入 `SUCCEEDED`、`FAILED`、`CANCELLED` 时同时清除两个租约字段。编排器通过 `cancel_requested_at` 记录已请求取消，等待运行中的作业退出。 |
| `sandboxes` | `task_id` 标记归属，已关联时记录 `run_id`、`job_id`、`lease_owner`，容器创建后记录 `provider_ref`。Worker 记录 `step_expires_at` 和 `ttl_expires_at`。配额 `quota` 为 JSON 对象，包含 `cpu_millicores`、`memory_bytes` 和 `pids`。新任务另有 `disk_bytes` 和容器可写层的 `disk_mode`。资源采样和停止原因见[任务资源审阅](api.md#任务资源审阅)。API 同时写入 `requested_action`（`stop` 或 `release`）和 `action_requested_at`。 |
| `sandbox_cleanups` | 记录任务、运行、作业、沙箱、原因、结果、请求及处置时间、TTL 和配额。关联运行时在同一事务追加系统日志。排队撤销且没有沙箱时记录 `queue_withdrawal / no_container`。 |

[第 6 版迁移](../backend/src/reproagent/infrastructure/storage/migrations/0006_cleanup_claims.sql)为 v4、v5 升级的未销毁沙箱按任务、作业和运行匹配 `RUNNING` 作业，补齐缺失的 `lease_owner`。无法匹配的作业关联记录按失联或孤儿处理，未绑定作业的手动沙箱沿用取消、手动操作和 TTL 规则。

Supervisor 和 Provider 在写事务中领取清理，记录 `cleanup_reason`、`cleanup_token` 与 `cleanup_expires_at`，在事务外核验 Docker 身份和物理状态。清理租约为 4 秒，每 2 秒续期，过期可接管，只有当前令牌能提交结果。按名称核验容器后，持有者先补写 `provider_ref` 再清理。若已标记 `DESTROYED` 的沙箱出现迟到容器，Supervisor 仅在无持有者或租约过期时清除旧令牌，并在同一事务中记录容器 ID、恢复 `CREATING` 状态并重新安排清理。

失败保留待办并记录 `retry`。默认 `destroy_on_stop` 在手动停止或取消时确认负载停止并销毁容器。显式 `retain_until_ttl` 可保留已停止的容器，确认标记为 `STOPPED` 且 `retained_at` 非空。释放、TTL 到期、失联和命令超时强制销毁。确认容器消失后写入 `DESTROYED`。编排器根据物理确认结果完成任务取消和断点恢复。

任务控制由 Part 2 在同一事务中保存命令回执、变更作业租约和发布任务状态事件。排队暂停保留原作业，Worker 排除 `PAUSED` 任务。运行中暂停由 Worker 在调度或发布边界保存断点，恢复时核对任务、作业、操作、输入和阶段结果摘要，并验证引用工件。取消立即撤销作业租约，旧 Worker 不得发布结果。无容器的在途作业等待持有者确认或租约到期，有容器时由 Supervisor 或 Provider 确认已销毁或按策略停止保留。Web 仅根据任务详情和事件显示最终结果。

### 契约 E：全局共享领域契约（全体，Part 2 维护）

- [enums.py](../backend/src/reproagent/domain/enums.py) 是序列化值的来源。`WAITING_USER` 必须提供原因。Run 状态、Sandbox 状态和 Verification 裁决独立记录。
- [models.py](../backend/src/reproagent/domain/models.py) 的版本化模型通过 `freeze()` 生成摘要，通过 `model_validate` 或 `model_validate_json` 读取并复核已保存的摘要。v1 规范化使用键排序、紧凑 UTF-8 JSON 和 SHA-256，保留业务数组顺序，拒绝非有限数。进入模型的时间统一为 UTC。目标和方案的 `content_hash` 排除自身和顶层创建时间，绑定版本标识与授权内容。Oracle 的 `bundle_hash` 绑定按相对路径排列的测试文件及其工件摘要和断言，Verifier 负责复核实际文件。
- [TaskOrchestrator](../backend/src/reproagent/application/orchestrator.py) 的按钮和对话确认共用版本校验。消息端点仅在澄清空闲、明确确认原目标且 `reviewed_goal` 绑定当前 `reviewed` 与 `expected_revision` 时冻结目标。模型的 `confirms_goal` 不能单独触发确认。版本、摘要或修订号变化返回 `stale_confirmation`，阶段或候选选择冲突返回 `confirmation_conflict`，缺少资源返回 `not_found`。
- 澄清通过 `RunContext.on_delta` 推送阶段、可展示摘要及正文。工具模式用 `update_goal_facts` 更新目标，用 `set_direction` 标记讨论方向，直接流式返回自然语言正文。模型适配器标记可重试的传输错误，澄清调用统一控制五次网络重试上限，每次请求经过计量与额度检查。控制平面负责停止、保存正文与步骤、发布终态和按失败回复编号重新提交。Web 在本轮结束后重新读取目标供用户审阅。
- 方案确认一次提交已审阅草稿的版本号、摘要及选择。后端按已确认的目标校验草稿，冻结已审阅的 Oracle 引用及正式方案包。`Confirmation` 绑定正式版本的任务、类型、对象 ID、版本号与摘要。
- [TaskRepository.commit_transition](../backend/src/reproagent/infrastructure/storage/task_repository.py) 在同一 SQLite 事务写入已确认版本、`Confirmation`、递增的任务修订号和首条 `QUEUED` 作业。Worker 按 `jobs.kind` 分派。`research` 从载荷 `goal_version` 读取准确的 `VersionRef`。`execute` 从载荷 `package_version` 读取准确的 `VersionRef`，并使用同事务创建的 `run_id`。两类作业的 `operation_id` 均为作业类型、冒号与正式版本摘要的拼接。发布审阅草稿也递增修订号，确认只读取当前持久化的草稿。
- Worker 持有有效租约时才能写入作业结果。方案草稿或任务终态、运行结果与对应的 `plan.updated`、`report.ready`、`task.status_changed` 事件和作业终态在同一 SQLite 事务提交，实验工件通过 ArtifactStore 提前发布。研究作业没有 `run_id`，调用 `ResearchRunner` 时以 `job_id` 作为上下文关联标识。
- Worker 仅领取 `QUEUED` 作业，默认租约 9 秒，每 2 秒续租。Supervisor 按租约回收失联进程的容器，保留作业与运行记录供恢复流程处理。
- 破坏性字段变更须独立提交 PR，并由至少 1 名下游模块成员 Review 后合并。

---

## 4. 阶段里程碑与协作约定

| 阶段 | 核心目标 | 跨模块联合验收标准 |
| --- | --- | --- |
| **M0 契约冻结** | 锁定 `domain/` 模型与 `ports.py`、`docs/api.md`、`apps/web/DESIGN.md`，跑通模型 API 与 Docker 最小 PoC | 契约基线 PR 合并，四方可用 Mock/Stub 独立开发 |
| **M1 单案闭环** | 围绕 `pandas CSV Int64` 黄金案例跑通 Web → API → Worker → Research → Execution → Baseline/Verify → Report 全链路 | 真实输入故障到输出 `VERIFIED_CONDITIONAL` 报告与可下载复现包 |
| **M2 安全与韧性** | 补齐 6 页完整体验、HITL 弹窗、四维预算熔断、PolicyGuard 全拦截、Supervisor 强杀与断点恢复、多候选隔离 | 通过“篡改断言作弊”“越权路径”“强杀 Worker 恢复”三大破坏性演练 |
| **M3 多端与验收** | 交付浏览器插件（`apps/extension`）、Tauri 2 桌面/移动端（`apps/tauri`）、多案例回归基准与最终文档 | 全量 E2E 基准报告产出，CI 全绿 |

### 协作补充（对齐 [代码协作规范](contributing.md)）
- 分阶段 Issue 化清单与 `gh` CLI 批量同步指南见[分阶段 TODO 与 Issue 同步](todos/README.md)。
- 推荐提交与 PR `scope`：
  - Part 1：`web`、`ext`、`tauri`、`design`
  - Part 2：`domain`、`api`、`orchestrator`、`storage`、`worker`
  - Part 3：`agent`、`mcp`、`gateway`、`search`
  - Part 4：`sandbox`、`verifier`、`supervisor`、`report`、`e2e`
- 优先采用小步 PR（聚焦单一子目标），后端与 Docker 联调统一以 Linux / WSL 环境为准。

## 分层验证协作契约

研究模块提交变更目标与独立业务规则。执行模块提交真实快照、锁与补丁。验证模块负责系统检查、断言编号、比较、证据和重演。研究模型仅能在探索型验收补充采集程序或在失败后建议修订，无法覆盖裁决。界面区分系统检查、预设规则、补充检查和仅重验版本。字段见 [API 契约](api.md#分层验证字段)。
