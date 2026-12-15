# ReproAgent Web 设计规范

本规范供前端开发、设计评审和 AI 辅助开发使用。领域状态以[领域枚举](../../backend/src/reproagent/domain/enums.py)为准，业务主线参考 [Assignment 2 第 5 章](../../docs/reference/assignment2/assignment2.md#5-界面与用户体验设计) 与 [Part 1 TODO](../../docs/todos/part1-frontend.md)。

## 视觉基调与技术栈

- **单一深色工程工作台（Dark-Only）**：不维护明暗双主题切换以降低复杂度，面向开发者长时间排错、审阅终端日志与 Diff 的场景优化。
- **样式与图标体系**：采用 **Tailwind CSS v4**（`@tailwindcss/vite` + CSS `@theme` Token）与 **`lucide-react`** 矢量图标；禁止使用原始 Unicode 符号或 Emoji 充当功能图标。
- **Agent-First 交互入口**：默认首页（`/`）为对标 ChatGPT / Claude 范式的 **Research Agent 对话页**，采用全视口锁定（`h-dvh`）与可折叠历史会话侧栏。在首页发起首轮提问、上传附件或导入公开链接后，无缝跳转至 `/tasks/:id/chat`，与右侧可折叠目标卡片画布（Artifact 抽屉）协同完成目标确认，并通过顶部紧凑四阶段分段切换条进入研究、执行与报告阶段；结构化表单建单仅作为备用入口保留在任务总览页（`/tasks`）。

## 布局与核心路由

桌面采用 `h-dvh overflow-hidden` 全视口应用壳层：左侧可折叠会话栏宽度 `256px`（`w-64`），包含品牌标识、折叠按钮、「新对话」主入口、次级导航（`任务总览` / `资源与模型`）、按时间分组（今天 / 近 7 天 / 更早）的历史会话列表（支持未确认草稿删除）与单行连接状态；窄屏（`< md`）收起为紧凑顶栏与抽屉菜单。对话和研究页均占满剩余高度。对话输入框固定在底部。研究文档、证据栏与资料包各自滚动，资料包底部保留确认区。总览、设置、执行和报告页在主区内滚动，内容最大宽度为 `1440px`。

| 路由 | 页面与布局 | 主操作与交互重点 |
| --- | --- | --- |
| `/` | **Research 对话首页（空态）** | 垂直居中的极简问候语、一体化浮动圆角 Composer（支持自动增高、`Enter` 发送、`Shift+Enter` 换行与 IME 保护、附件暂存与整窗拖拽、浮层 URL 导入）及 4 个快捷场景建议；发送首条内容后无缝跳转至 `/tasks/:id/chat`。 |
| `/tasks` | **任务总览** | 顶部并列「传统表单新建」与「与 Agent 对话建单」，4 张 Bento 指标卡（待确认 / 执行中 / 排队中 / 沙箱占用），高密度任务表支持搜索与状态筛选，窄桌面自动折叠次要列确保右侧操作按钮常驻可见。 |
| `/tasks/:id/chat` | **目标对话与卡片** | 顶部为单行紧凑任务栏（标题、状态徽章、四阶段分段切换条 `对话 / 研究 / 执行 / 报告` 与右侧目标卡片开关）；主体左栏为无厚重外框的对话流（用户气泡 + Agent Markdown/代码块排版 + 乐观发送/思考态 + 底部吸底 Composer）；右栏为可折叠、高密度的 `Goal Card` Artifact 抽屉（分组事实、等级与来源、独立验收、指定方法、折叠预算摘要、草稿编辑弹窗与底部确认按钮）。 |
| `/tasks/:id/research` | **研究与方案审阅** | 研究文档以冻结目标、实际和预期行为开头，标明自动研究或验证指定方案。各方案分别列出前提、步骤、外部出处和 Agent 推导。点击引用可读摘录，从来源可反向定位方案。实验资料包沿用目标卡片的侧栏样式，展示验证判据、执行边界、运行环境与预算。 |
| `/tasks/:id/execution` | **执行工作台** | 复用任务顶栏，下方依次展示环境准备、基线复现、方案执行、独立验证。日志占满主区，报告发布后可按候选和尝试查看文件变更。运行详情可折叠。 |
| `/tasks/:id/report` | **验证报告** | 顶部展示运行主裁决和资料包版本。按方案和尝试切换来源、三阶段结果、断言、验证证据、适用范围、日志与补丁。运行级文件区提供原始报告、单工件与复现包下载。 |
| `/settings` | **资源与模型** | 顶部本地沙箱列表与操作，中段并列 Research / Execution 双 Agent 模型接入与掩码 API Key 配置，底部为新任务默认配额。 |

## 深色设计 Token

所有颜色和字体定义在 [styles.css](src/styles.css) 的 `@theme` 块中。前景色均针对深色表面校验可读性。

| Token | 值 | 用途 |
| --- | --- | --- |
| `--color-canvas` / `--color-sidebar` | `#090B10` / `#0D1017` | 页面画布、左侧导航栏底色。 |
| `--color-surface` / `--color-elevated` / `--color-hover` | `#11151E` / `#171C28` / `#1E2433` | 面板、嵌套卡片/输入控件、悬停高亮表面。 |
| `--color-terminal` | `#080A0F` | 终端日志与代码块背景。 |
| `--color-border` / `--color-border-strong` | `#1F2533` / `#2F384D` | 1px 面板细描边、控件轮廓与悬停边框。 |
| `--color-ink` / `--color-ink-secondary` / `--color-ink-muted` | `#F3F4F6` / `#A1A9BC` / `#7C859B` | 主文字、次级说明、辅助元信息。 |
| `--color-accent` / `--color-accent-hover` / `--color-accent-text` | `#4F46E5` / `#4338CA` / `#818CF8` | 主按钮实心底（配白字）、主按钮悬停、深底上的高亮文字与焦点色。 |

| 语义 | 文本色 | 背景 / 描边 | 用途 |
| --- | --- | --- | --- |
| 中性 | `text-slate-300` | `bg-slate-400/10` / `border-slate-400/20` | 草稿、静止状态、未知事实。 |
| 信息 | `text-indigo-300` | `bg-indigo-500/15` / `border-indigo-400/30` | 研究中、执行中、推断、Tool Gateway 标识。 |
| 成功 | `text-emerald-300` | `bg-emerald-500/12` / `border-emerald-500/30` | 已完成、已确认、有条件验证通过、`Policy OK`、Diff 新增行。 |
| 注意 | `text-amber-300` | `bg-amber-500/12` / `border-amber-500/30` | 等待用户确认、人工门禁、证据不足。 |
| 失败 | `text-rose-300` | `bg-rose-500/12` / `border-rose-500/30` | 失败、已复现未解决、高风险操作、Diff 删除行。 |

| 层级 | 规格 |
| --- | --- |
| 字体 | UI 使用 `Inter`、`"Segoe UI"`、`"PingFang SC"`、`"Microsoft YaHei"`、`system-ui`；代码、编号、版本、日志与 Diff 使用 `JetBrains Mono`、`"Cascadia Code"`、`Consolas`、`monospace`。 |
| 数字排版 | 所有 KPI 指标、耗时、时间戳、行号、序号与配额数值强制启用 `tabular-nums`。 |
| 圆角与描边 | 面板圆角 `12px`（`rounded-xl`），按钮与输入框圆角 `8px`（`rounded-lg`），徽章 `rounded-full` / `rounded-md`；表面间以 `1px` 低饱和细描边分层，克制使用阴影。 |

## 状态、版本与组件约定

- **任务状态与等待原因**：任务状态（`CREATED`、`WAITING_USER`、`RESEARCHING`、`EXECUTING`、`PAUSED`、`CANCELLING`、`CANCELLED`、`COMPLETED`、`FAILED`）与五种等待原因（`confirm_goal`、`confirm_package`、`budget_exhausted`、`plan_change`、`recovery_uncertain`）均通过 [components.tsx](src/components.tsx) 中的映射表转为中文标签，不在界面裸露内部枚举名。
- **事实等级与五态裁决**：事实等级（`confirmed` / `inferred` / `unknown`）由 `FactLevelTag` 配合图标与语义色展示；五种验证裁决（`VERIFIED_CONDITIONAL`、`REPRODUCED_UNRESOLVED`、`NOT_REPRODUCED`、`INCONCLUSIVE`、`ENVIRONMENT_UNSUPPORTED`）在报告页展示对应结论与适用边界说明。
- **研究页布局**按扣除会话栏后的可用宽度切换。达到 `1120px` 且有来源时，证据、文档和资料包并排展示。低于 `1120px` 时，引用在方案内展开，全部来源可切换查看。低于 `810px` 时，底栏显示已选数量和审阅入口，资料包占满主区。返回或按 Esc 后焦点回到入口，保留选择和阅读位置。
- **版本与确认**使用 `VersionTag` 区分草稿和已冻结版本。目标可通过按钮或明确的对话消息确认。候选方案默认不勾选，允许多选。用户在资料包底部核对已选方案，点击“冻结资料包并执行”才提交。版本冲突后清空选择，待用户重新审阅。已冻结时仅供回顾，不根据研究草稿推断冻结时的选择。
- **按钮层级**：`Button` 统一提供 `primary`（每决策区仅 1 个）、`secondary`、`ghost`、`danger` 四种语义变体。

## 可访问性与长日志

- 所有正文、次级文字、徽章文本与终端/Diff 字符在对应深色背景上满足 **WCAG AA ≥ 4.5:1** 对比度；控件轮廓与焦点环清晰可见（`2px solid #818CF8`，`outline-offset: 2px`）。
- 保留「跳转到主要内容」链接；路由切换后将焦点移至 `<main>`；弹窗支持 `Escape` 关闭；动画遵循 `prefers-reduced-motion`。
- 真实模式下，已完成任务在总览和历史侧栏都打开执行记录。顶栏保留“已完成”状态，当前选中的页面与任务已达到的阶段分别标识。
- 执行区按实际可用宽度排版。展开运行详情时至少 1120px 可并排显示日志和补丁，收起后至少 900px 即可并排。更窄时通过按钮切换。低于 810px 时详情独占主区，按 Esc 返回原视图并恢复焦点。
- 对话、研究和执行共用任务订阅，任务顶栏标明连接、重连、补齐和历史读取失败状态。按 `event_id` 去重、按 `seq` 排序。对话显示脱敏的工具调用结果，研究记录按 `job_id` 分组，旧记录标明轮次未知。执行日志按 `run_id` 隔离。
- 终端默认显示最后 100 条匹配日志，可逐页加载更早的记录或展开全部。虚拟列表按实际行高渲染视口及附近记录。筛选与复制覆盖已读取的匹配日志。向上滚动或展开历史时暂停跟随，新增数量保留至恢复跟随。
- 人工审批按请求展示触发原因、冻结版本、权限与预算差异和证据。仅显示服务端允许的决策，过期后收起操作。Esc 关闭弹窗，不提交决议。
- 任务控制以任务详情为准。等待暂停或停止时展示进度，逐个列出沙箱策略及原定到期时间。运行记录撤销后仍须等待任务终态。
- 运行详情显示运行编号、资料包版本、阶段与最近事件。未接入的资源指标集中说明。报告发布后才读取尝试对应的补丁，下载或校验错误仅影响当前预览。
- 已完成任务从总览、历史侧栏和执行页可直达报告。无尝试时展示基线结果。基线断言通过表示观察到原故障，修复断言通过表示满足该项要求。两侧按断言编号对齐，保留单侧检查。
- 报告明细不可读时保留接口提供的主裁决、三阶段结果和文件摘要，支持重试。未取得报告摘要时不预设裁决。单个工件不可用时仍可查看其他证据，不能仅凭 404 判断文件已过期。

## Do’s & Don’ts

| 应做 | 避免 |
| --- | --- |
| 复用 `@theme` 深色 Token、`Button` / `Panel` 等基础组件及 `lucide-react` 图标。 | 引入浅色硬编码样式、高饱和霓虹渐变或 Emoji/Unicode 假图标。 |
| 明确区分 Mock 演示模式与真实 API 模式；真实模式未接入能力时显式提示待接入。 | 在真实模式下自动回退到 Mock，或将前端演示态伪装为后端真实执行成功。 |
| 仅由宿主机控制平面持久化凭据，界面仅展示掩码输入。 | 将 API Key 写入浏览器存储或日志输出。 |

规范参考 [awesome-design-md](https://github.com/VoltAgent/awesome-design-md)、[UI UX Pro Max](https://github.com/nextlevelbuilder/ui-ux-pro-max-skill) 与 [WCAG 2.2 对比度标准](https://www.w3.org/WAI/WCAG22/Understanding/contrast-minimum.html)。
