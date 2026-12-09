# ReproAgent Web 设计规范

本规范供前端开发、设计评审和 AI 辅助开发使用。领域状态以[领域枚举](../../backend/src/reproagent/domain/enums.py)为准，业务主线参考 [Assignment 2 第 5 章](../../docs/reference/assignment2/assignment2.md#5-界面与用户体验设计) 与 [Part 1 TODO](../../docs/todos/part1-frontend.md)。

## 视觉基调与技术栈

- **单一深色工程工作台（Dark-Only）**：不维护明暗双主题切换以降低复杂度，面向开发者长时间排错、审阅终端日志与 Diff 的场景优化。
- **样式与图标体系**：采用 **Tailwind CSS v4**（`@tailwindcss/vite` + CSS `@theme` Token）与 **`lucide-react`** 矢量图标；禁止使用原始 Unicode 符号或 Emoji 充当功能图标。
- **Agent-First 交互入口**：默认首页（`/`）为 **Research Agent 对话窗口**，用户在自然语言对话中由 Agent 调用注册在 **Tool Gateway** 的平台工具完成建单、填充目标卡片、检索方案与移交 **Execution Agent**；同时保留传统 **Task Orchestrator 表单新建弹窗**与任务总览视图（`/tasks`）。

## 布局与核心路由

桌面左侧栏固定宽度 `240px`（`w-60`），包含品牌标识、「新建 Agent 对话」主入口、主导航（`Research 对话` / `任务总览` / `资源与模型`）、近期任务会话快捷切换与底部工作区连接状态卡。内容区最大宽度 `1520px`，取消冗余全局顶栏。窄屏（`< md`）转为顶部导航与单列堆叠；表格与代码块在各自滚动容器内横向滚动。

| 路由 | 页面与布局 | 主操作与交互重点 |
| --- | --- | --- |
| `/` | **Research 对话首页** | 空态居中对话输入、`附加样本`、`Tool Gateway` 已注册工具列表浮层及 4 个快捷场景；发起对话后自动切换为「左对话流 + 右实时任务画布」双栏，内联展示可折叠的工具调用轨迹（`PolicyGuard` 状态、耗时、参数预览）与实时目标/方案画布，底部提供传统表单新建与任务总览入口。 |
| `/tasks` | **任务总览** | 顶部并列「传统表单新建」与「与 Agent 对话建单」，4 张 Bento 指标卡（待确认 / 执行中 / 排队中 / 沙箱占用），高密度任务表支持搜索与状态筛选，窄桌面自动折叠次要列确保右侧操作按钮常驻可见。 |
| `/tasks/:id/chat` | **目标对话与卡片** | 左栏问题澄清对话、附件芯片与底部输入区；右栏结构化 `Goal Card`（事实等级、来源出处、环境标签与四维预算），底部固定保存草稿与确认目标入口。 |
| `/tasks/:id/research` | **研究与方案审阅** | 左栏证据来源摘录、中栏可单选对比的候选方案与代码块、右栏冻结 `Verification Oracle` 判据与安全/预算边界；点击方案内的来源徽章可联动高亮左侧证据。 |
| `/tasks/:id/execution` | **执行监控** | 顶部 4 阶段管线（环境准备 → 基线复现 → 方案执行 → 独立验证）；主体为三区网格：IDE 风格终端控制台（内联筛选、自动跟随、复制、历史分页与 SSE 实时流）、GitHub 风格 Unified Diff（文件头、`+N/-M` 统计、双列行号与 hunk 分隔条）、以及右侧资源与租约遥测卡。 |
| `/tasks/:id/report` | **验证报告** | 顶部裁决 Hero 卡（突出 5 种裁决语义及适用边界）；主体左栏为三段式验证与基线/修复断言对照表，右栏为 Run/Oracle 溯源与复现工件清单，底部提供复现包下载。 |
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
- **版本与门禁**：`VersionTag` 统一使用 `v{version} · 草稿` 或带锁图标的 `v{version} · 已冻结`。目标确认与方案确认在按钮确认和对话明确文字确认下具有同等效力，真实固化与外发由后端门禁负责。
- **按钮层级**：`Button` 统一提供 `primary`（每决策区仅 1 个）、`secondary`、`ghost`、`danger` 四种语义变体。

## 可访问性与长日志

- 所有正文、次级文字、徽章文本与终端/Diff 字符在对应深色背景上满足 **WCAG AA ≥ 4.5:1** 对比度；控件轮廓与焦点环清晰可见（`2px solid #818CF8`，`outline-offset: 2px`）。
- 保留「跳转到主要内容」链接；路由切换后将焦点移至 `<main>`；弹窗支持 `Escape` 关闭；动画遵循 `prefers-reduced-motion`。
- 历史日志按游标分页加载，实时 SSE 按 `event_id` 幂等去重；`TerminalLogViewer` 支持关键字过滤、暂停/恢复自动滚动与复制。M2 补齐虚拟滚动与断线增量补拉。

## Do’s & Don’ts

| 应做 | 避免 |
| --- | --- |
| 复用 `@theme` 深色 Token、`Button` / `Panel` 等基础组件及 `lucide-react` 图标。 | 引入浅色硬编码样式、高饱和霓虹渐变或 Emoji/Unicode 假图标。 |
| 明确区分 Mock 演示模式与真实 API 模式；真实模式未接入能力时显式提示待接入。 | 在真实模式下自动回退到 Mock，或将前端演示态伪装为后端真实执行成功。 |
| 仅由宿主机控制平面持久化凭据，界面仅展示掩码输入。 | 将 API Key 写入浏览器存储或日志输出。 |

规范参考 [awesome-design-md](https://github.com/VoltAgent/awesome-design-md)、[UI UX Pro Max](https://github.com/nextlevelbuilder/ui-ux-pro-max-skill) 与 [WCAG 2.2 对比度标准](https://www.w3.org/WAI/WCAG22/Understanding/contrast-minimum.html)。
