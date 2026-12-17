# Part 1 TODO｜交互工作台与多端接入

- **独占目录**：`apps/web/`、`apps/extension/`、`apps/tauri/`
- **提交 Scope**：`web`、`ext`、`tauri`、`design`（遵守[代码协作规范](../contributing.md)）
- **参考实现**：`VoltAgent/awesome-design-md`、`nextlevelbuilder/ui-ux-pro-max-skill`、Linear / Vercel 工程工作台、OpenAPI-TS + MSW
- **基线依据**：[架构分工与模块契约](../work-division-and-contracts.md) · [Assignment 2（第 5 章 UI-01~UI-09）](../reference/assignment2/assignment2.md) · [ReproAgent SRS](../reference/srs/ReproAgent_SRS.pdf)

---

## M0｜契约冻结与前端脚手架

### 阶段目标
建立统一设计系统与工程底座，锁定前后端接口契约，使前端在后端未就绪时即可基于 Mock 独立推进。

### 实施清单
- [ ] **设计系统文档（`design`）**：编写 `apps/web/DESIGN.md`（参考 `awesome-design-md` 与 `ui-ux-pro-max-skill`），对齐 `UI-01~UI-09` 视觉基调，固化色彩/字体/间距/语义徽章 Token（任务状态、事实等级 `confirmed/inferred/unknown`、5 种验证结论）及对比度 ≥ 4.5:1、键盘导航等 Do's & Don'ts 规范。
- [x] **基础工程与路由（`web`）**：在 `apps/web/` 接入样式体系、Research Agent 对话首页（`/`）、任务总览、四个任务阶段页、设置页、侧边栏壳层与状态管理（TanStack Query + Zustand）。
- [x] **通用基础组件（`web`）**：封装 `StatusBadge`、`FactLevelTag`、`VersionTag`、`ExecutionTerminal`、`CodeDiffViewer` 及骨架屏/错误提示组件。
- [x] **契约生成与 Mock 桩（`web`）**：通过 `openapi-typescript` 生成任务生命周期类型，由 MSW 驱动两阶段确认、历史分页、SSE 及报告下载样例。

### 跨部分配合
- **依赖 Part 2**：获取初版 [API 契约](../api.md)、`openapi.json` 与 SSE 事件信封格式（`{event_id, seq, task_id, run_id?, type, timestamp, payload}`），并联合评审字段完整性。
- **向 Part 2 反馈**：确认前端页面所需的聚合字段（如 Dashboard 4 指标卡统计、沙箱配额与心跳摘要、分页游标格式），避免后续页面拼装多次请求。
- **解耦方式**：未接入真实后端前，全程通过 MSW 驱动页面开发与交互评审。

### 阶段验收
- `apps/web/DESIGN.md` 经团队评审冻结；
- `apps/web` 可通过路由浏览空态/Mock 壳层，`npm run build` 通过。

深色工作台的设计见 [DESIGN.md](../../apps/web/DESIGN.md)，MSW 演示和契约生成的验证方法见[开发指南](../development.md#前端-m0-演示与契约生成)。

---

## M1｜单案端到端垂直切片（Web 核心 5 页闭环）

### 阶段目标
完成 `UI-01 ~ UI-05` 主流程开发并从 MSW 切换至 Part 2 真实 API/SSE，跑通 `pandas CSV Int64` 黄金案例全链路展示与交互。

### 实施清单
- [ ] **任务总览页 UI-01（`web`）**：实现顶部 4 指标卡（待确认 / 执行中 / 排队中 / 沙箱占用）、任务搜索与状态筛选列表、按状态直达对应阶段的快捷操作按钮。
- [x] **目标对话与卡片页 UI-02（`web`，#68、#51）** 支持对话、URL 导入、附件、编辑目标事实及来源核对、独立验收、研究模式与四维预算。按钮和对话确认都绑定审阅版本，换版需重新授权（FR-01/02/04/09/10/11/12）。
- [ ] **研究与方案审阅页 UI-03（`web`）**：实现左中右三栏——左栏证据来源与原文摘录，中栏候选方案对比（区分外部引用与 Agent 推导，支持单选/多选与研究模式展示 FR-08/10），右栏冻结 `Verification Oracle` 断言列表、运行环境、写入/网络边界与预算审阅，点击“确认资料包并开始实验”固化版本（FR-11/12）。
- [x] **执行工作台 UI-04（`web`，#19）** 已接入四阶段进度、实时与历史日志、按方案和尝试切换的 Unified Diff、运行详情及已完成任务入口（FR-18/20/21/22/31）。未提供的资源字段标明待接入，暂停、恢复和取消已接入任务状态机（#48、#51）。真实多候选工件联合验收见 #76、#27。
- [x] **验证报告页 UI-05（`web`，#20）** 已接入五态主裁决、三阶段验证、断言对照、适用条件与未验证范围。逐候选展示来源、日志、独立验证证据和补丁。支持单工件预览下载及运行级 ZIP 下载，明细缺失时保留可读摘要（FR-19/20/21）。
- [x] **真实后端联调（`web`，#20）** 首页对话与总览表单均通过真实 REST 和 SSE 完成两阶段确认、执行、报告及下载，核对跨页与刷新恢复（FR-24/31）。[离线 Worker 联调](../development.md#验证) 的裁决为 `INCONCLUSIVE`，真实模型、Docker 和重演另见 #27。

### 跨部分配合
- **依赖 Part 2**：消费已实现的 REST 接口、SSE 实时流及工件下载端点；按 `openapi.json` 更新 TS 类型。
- **配合 Part 3 / Part 4**：验证 Research 事实等级字段、Execution 实时日志/Diff 格式、以及 Verifier 报告 JSON 字段在页面中的准确渲染（如空字段、失败堆栈、`NOT_REPRODUCED` 态展示）。
- **联合验收节点**：参与四方 M1 端到端 Demo，在浏览器完成从提问到下载复现包的完整操作。

### 阶段验收
- Web 端完整走通 `pandas CSV Int64` 案例无阻塞、无控制台报错；
- `npm run build` 通过，主流程关键交互具备基础组件测试。

---

## M2｜完整控制体验、HITL 弹窗与断线韧性

### 阶段目标
补齐设置页、人工审批弹窗、断线增量对齐与历史对比等生产级交互体验，支撑安全与韧性演练。

### 实施清单
- [x] **资源与模型配置页 UI-06（`web`，#50）** 设置页读取沙箱用量、配额和 TTL，停止、保留及释放后等待真实回写。双模型独立保存和测试，新任务默认配额在建单时固定。见[设置页联调](../development.md#ui-06-资源与模型)与[验收记录](../m2-e2e/part1-settings-consent.md)（FR-25/26/27）。
- [x] **人工审批和任务控制（`web`，#51）** 审批弹窗展示预算、权限差异和现场证据，支持预算追加、方案换版、恢复决策及 Codex 请求。取消时区分撤销排队、等待停止和已取消，按沙箱展示原定 TTL。见[审批联调](../development.md#审批联调)与[任务控制联调](../development.md#任务控制联调)（FR-22/24/27）。
- [x] **数据外发首次确认提示（`web`，#50）** 建单和克隆前按角色告知。模型列表和连接测试由点击直接触发。任务顶栏回读原告知与用量，范围变更或额度耗尽后不自动重发。见[外发授权回读](../api.md#外发授权回读)与[离线接收端核验](../m2-e2e/part1-settings-consent.md#告知与实际请求)（FR-33）。
- [x] **长日志性能与历史分页（`web`，#52）** 终端支持动态行高的万行虚拟滚动、逐页加载、全量展开、筛选、复制与暂停跟随（SRS 7.2）。
- [x] **SSE 游标补拉与幂等去重（`web`，#52）** 对话、研究与执行共用事件流和顶栏连接状态，按任务续传、研究轮次和 Run 分组。[验证步骤](../development.md#验证)覆盖分页交叠、断线、切换任务与终态尾部（FR-31）。
- [x] **账单明细、重跑与历史对比（`web`，#53）** 任务预算与报告展示分项成本、计量依据和下载及调度耗时。报告支持重跑、并排核对判据与断言、克隆独立草稿和读取归档摘要。见[任务账单联调](../development.md#任务账单联调)与[运行历史联调](../development.md#运行历史联调)（FR-28/29/30，SRS 7.2）。

### 跨部分配合
- **依赖 Part 2**：对接分页事件查询、`after_seq` 增量补拉、HITL 决策提交、设置读写、重跑/克隆与账单统计接口。
- **配合 Part 3**：联调首次外发提示、双模型连通性测试返回码、以及预算耗尽/方案越界挂起卡片的字段呈现。
- **配合 Part 4**：联调 UI-06 沙箱停止/释放与 Supervisor 回收后的实时状态同步、以及 Worker 崩溃后 `recovery_uncertain` 现场证据展示。

### 阶段验收
- 断网/刷新页面后事件流自动对齐，无事件丢失与重复渲染；
- M2 破坏性演练中，预算熔断、越权审批、强杀恢复、过期清理均在前端清晰呈现且可操作。

---

## M3｜多端接入与最终打磨

### 阶段目标
交付浏览器插件与 Tauri 2 桌面/移动端入口，完成跨浏览器与可用性回归。

### 实施清单
- [ ] **浏览器插件 MV3（`ext`）**：在 `apps/extension/` 实现 Chrome/Edge 插件，支持抓取当前 GitHub Issue / Stack Overflow URL、页面标题、用户选中内容或指定回复，弹出轻量卡片一键创建 ReproAgent 草稿并跳转工作台（FR-03）。
- [ ] **Tauri 2 桌面与移动端壳（`tauri`）**：在 `apps/tauri/` 封装 `apps/web` 产物，支持配置服务端地址与远程 HTTPS 鉴权 Token；按 `UI-07 ~ UI-09` 完成窄屏单列响应式布局适配（任务列表、目标确认、Agent 对话、方案审阅与报告）。
- [ ] **可用性与跨浏览器回归（`web`）**：核查 `DESIGN.md` 对比度、键盘快捷键、错误提示可操作性及主流 Chromium / 桌面浏览器兼容性（SRS 7.7）。

### 跨部分配合
- **依赖 Part 2**：联调浏览器插件导入接口（含 CORS/本地鉴权）及 Tauri 远程访问 Bearer Token 鉴权。
- **配合全组**：产出最终演示录屏/截图与前端验收检查记录。

### 阶段验收
- 浏览器插件可从真实 GitHub Issue / Stack Overflow 页面一键导入任务；
- Tauri 桌面端可连接本地/远程服务完成完整任务流程；CI `Build Web app` 全绿。
