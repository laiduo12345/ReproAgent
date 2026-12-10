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
- [x] **通用基础组件（`web`）**：封装 `StatusBadge`、`FactLevelTag`、`VersionTag`、`TerminalLogViewer`、`CodeDiffViewer` 及骨架屏/错误提示组件。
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

当前 #16～#19 及 #20 的页面交互已有 Mock 实现，并已连接现有正式 API：真实 SQLite + 离线 Worker 下验证了任务创建、目标编辑/文字确认、附件上传、方案确认、SSE、报告及下载；任务与版本刷新后可恢复。预算/环境/研究模式更新和控制/遥测尚缺正式契约，公开链接成功抓取还需外网验收。真实 Docker/Agent 的黄金案例验证仍待上下游完成，因此 M1 联合验收不标记完成。操作和接口缺口见[开发指南](../development.md#前端-m1-演示与契约生成)。

### 阶段目标
完成 `UI-01 ~ UI-05` 主流程开发并从 MSW 切换至 Part 2 真实 API/SSE，跑通 `pandas CSV Int64` 黄金案例全链路展示与交互。

### 实施清单
- [ ] **任务总览页 UI-01（`web`）**：实现顶部 4 指标卡（待确认 / 执行中 / 排队中 / 沙箱占用）、任务搜索与状态筛选列表、按状态直达对应阶段的快捷操作按钮。
- [ ] **目标对话与卡片页 UI-02（`web`）**：实现左右双栏——左栏支持对话流、公开 URL 导入、样本文件/日志拖拽上传与发送状态即时反馈（FR-01/02）；右栏实时展示并编辑 `Goal Card`（事实等级与出处引用）、四维预算设置，支持点击“确认目标并开始研究”或对话明确确认（FR-04/09/11，SRS 7.1）。
- [ ] **研究与方案审阅页 UI-03（`web`）**：实现左中右三栏——左栏证据来源与原文摘录，中栏候选方案对比（区分外部引用与 Agent 推导，支持单选/多选与研究模式展示 FR-08/10），右栏冻结 `Verification Oracle` 断言列表、运行环境、写入/网络边界与预算审阅，点击“确认资料包并开始实验”固化版本（FR-11/12）。
- [ ] **执行监控页 UI-04（`web`）**：实现四阶段进度条（环境准备 → 基线复现 → 方案执行 → 独立验证）、实时终端日志面板、文件 Unified Diff 视图、右侧 CPU/内存/剩余时限/Token/Worker 心跳卡片，以及基础暂停/取消操作（FR-21/22）。
- [ ] **验证报告页 UI-05（`web`）**：实现 5 种验证结论徽章、三段式判断（环境准备 / 基线复现 / 独立验证）与适用条件/未验证范围说明、基线 vs 修复断言逐项对比表、单工件预览下载与一键下载复现包 `.zip`（FR-19/20）。
- [ ] **真实后端联调切换（`web`）**：替换 MSW 为 Part 2 真实 REST + SSE，验证页面刷新后草稿、确认态与进度正确恢复（FR-24）。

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
- [ ] **资源与模型配置页 UI-06（`web`）**：实现本地沙箱管理表（展示归属任务、配额、运行时长、TTL，支持停止/释放及取消后保留策略选择 FR-22/25）；实现 Research / Execution 双 Agent 模型独立配置、API Key 掩码、连通性测试与默认配额保存（FR-26/27）。
- [ ] **HITL 决策审批抽屉/弹窗（`web`）**：针对 `waiting_reason`（`budget_exhausted`、`plan_change`、`recovery_uncertain`）展示实时差异、触发原因与恢复/追加预算/放弃决策按钮，并支持响应 Codex 工具审批请求。
- [ ] **数据外发首次确认提示（`web`）**：在首次调用外部检索或第三方模型前弹出数据类别与去向确认框（FR-33）。
- [ ] **长日志性能与历史分页（`web`）**：终端日志支持关键字过滤、暂停滚动与虚拟滚动；历史事件列表支持分页加载（SRS 7.2）。
- [ ] **SSE 游标补拉与幂等去重（`web`）**：封装断线重连携带 `Last-Event-ID` / `after_seq` 补拉增量事件并按 `event_id` 幂等去重，顶部明确展示事件流连接状态（FR-31）。
- [ ] **账单明细、重跑与历史对比（`web`）**：在报告与任务详情中展示模型/检索/计算成本明细（区分实际值与预估）及环境下载/调度耗时（FR-28，SRS 7.2）；实现一键重跑（新建 Run）、历史 Run 结论并排对比、任务克隆与过期文件清理后的归档元数据展示（FR-29/30）。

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
