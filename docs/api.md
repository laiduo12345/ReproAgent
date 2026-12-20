# API 契约

## `GET /api/health`

用于确认 API 进程可达。成功时返回 HTTP 200，响应体为 `{"status":"ok"}`。Web 工作台据此显示连接状态。

API 启动后可在 FastAPI 的交互式文档中查看接口结构并发起请求。[开发指南](development.md) · [FastAPI 接口文档](http://127.0.0.1:8010/docs)

## 实例访问

未配置远程访问的开发实例只接受本机回环访问。设置密码和 `REPROAGENT_PUBLIC_ORIGINS` 后，工作台支持局域网 HTTP，协议、主机和端口须与配置来源匹配。静态页面、静态资源、健康检查及登录入口允许匿名访问。其余接口（含文档、设置、上传、工件和事件流）均须登录。连接页对健康检查的跨域 GET 可获得 `workbench: 1` 兼容标识，响应不含实例数据。

| 请求 | 行为 |
| --- | --- |
| `POST /api/session` | 请求体 `{"password":"…"}`。返回 `mode`、`instance_id`、`expires`（Unix 秒）和 `csrf`。设置 180 天有效的 HttpOnly、SameSite=Lax 主机 Cookie。HTTP 按端口命名，HTTPS 使用 Secure 和 `__Host-` 前缀 |
| `GET /api/session` | 返回当前会话信息。开发实例返回 `{"mode":"local"}` |
| `DELETE /api/session` | 撤销当前会话，关闭其事件流，返回 `{"signed_out":true}` |
| `PUT /api/settings/access-password` | 请求体含 `password` 和 `new_password`。更新后换发新会话并撤销所有旧会话和插件凭据 |
| `POST /api/extension/session` | 同一实例密码，携带扩展 Origin。返回 `instance_id`、`expires` 和有效期 8 小时的 `token`，仅对当前扩展和目标站点有效 |
| `GET /api/extension/submissions/{uuid}` | 仅扩展可核对。返回 `task_id` 和 `payload_hash`，无回执为 404 |

工作台的写请求须同源，登录后附上 `X-CSRF-Token`。401 表示未登录、密码错误或会话过期，403 表示来源、操作或 CSRF 校验失败，429 表示短期登录次数过多。客户端恢复后先重读会话和最新业务版本，禁止自动重放确认操作。

扩展后台用 `Authorization: Bearer …` 和 `X-ReproAgent-Extension`（扩展自身来源）调用创建和回执接口，不发送 Cookie。创建时 `POST /api/tasks` 仅传 `prompt`，附 `X-Submission-ID` UUID，使用默认模型。回执摘要为去除首尾空白后提示词 UTF-8 的 SHA-256。任务 ID 为提交 UUID 的无连字符小写形式。重复提交返回 409。结果未知先核对编号和摘要，确认无回执后才可用原编号重发。删除任务不删除回执。

## 任务生命周期

任务、对话、进度、报告和事件均可通过真实 API 查询。启动 API 与离线 Worker 后，可从创建任务走通两阶段确认、报告与复现包下载。[启动方式](development.md#启动离线-worker) · [Web 联调 #20](https://github.com/laiduo12345/ReproAgent/issues/20)

| 方法与路径 | 成功响应 | 用途 |
| --- | --- | --- |
| `GET /api/dashboard/summary` | `200 DashboardSummary` | 获取待确认、执行中、排队及沙箱占用统计。 |
| `GET /api/tasks` | `200 TaskSummary[]` | 按可选的 `search` 和 `status` 查询列表。`search` 匹配任务编号或展示名。 |
| `POST /api/tasks` | `201 TaskDetail` | 创建任务。JSON 请求体可带首次描述 `prompt`，也可提交 `{}` 创建空白任务。 |
| `GET /api/tasks/{id}` | `200 TaskDetail` | 获取任务状态、修订号、已确认版本和最新运行编号。 |
| `GET /api/tasks/{id}/consent` | `200 OfflineConsent 或 OutboundGrant` | 读取当前外发范围、记录时间和累计请求计数。 |
| `DELETE /api/tasks/{id}` | `204` | 删除尚未确认目标的任务草稿。 |
| `GET /api/tasks/{id}/messages` | `200 TaskMessage[]` | 读取当前对话消息。 |
| `POST /api/tasks/{id}/messages` | `201 TaskMessage` | 提交文本消息，JSON 请求体包含 `text`，对话确认另带审阅上下文。 |
| `POST /api/tasks/{id}/messages/{reply_id}/retry` | `202 TaskDetail` | 对指定失败的助手回复重新发起澄清，返回新的 `clarification_id`。 |
| `POST /api/tasks/{id}/clarifications/{turn_id}/stop` | `200` | 停止指定澄清，返回 `status`。重复请求返回已有终态，不会停止新一轮。 |
| `POST /api/tasks/{id}/attachments` | `201 TaskMessage` | 上传一份文件并保存为任务消息，采用 multipart 的 `file` 和可选的 `text`。 |
| `POST /api/tasks/{id}/imports` | `201 TaskMessage` | 导入公开讨论正文，JSON 请求体包含 `url`。 |
| `GET /api/tasks/{id}/goal` | `200 GoalCardVersion` | 读取最新的目标卡片快照。 |
| `PATCH /api/tasks/{id}/goal` | `200 GoalCardVersion` | 更新目标草稿并生成新版本。 |
| `POST /api/tasks/{id}/goal/confirm` | `200 ConfirmationResponse` | 提交已审阅的目标版本。 |
| `GET /api/tasks/{id}/plan` | `200 PlanDraft` | 读取最新方案草案、候选方案、判据和执行边界。 |
| `GET /api/tasks/{id}/research-outcome` | `200 ResearchOutcome` 或 JSON `null` | 读取最近结束的研究作业及其来源、追问、警告和重试原因。已存在任务尚无研究结果时返回 null。 |
| `POST /api/tasks/{id}/plan/confirm` | `200 ConfirmationResponse` | 提交已审阅的草案版本和已选候选项。 |
| `GET /api/tasks/{id}/progress` | `200 RunProgress` 或 JSON `null` | 获取最近运行的状态与当前阶段。任务尚无运行时返回 `null`。 |
| `GET /api/tasks/{id}/runs/{run_id}/report` | `200 ReportResponse` | 读取结构化验证结果和已发布的报告、工件、复现包引用。 |
| `GET /api/tasks/{id}/artifacts/{artifact_id}` | `200 application/octet-stream` | 按任务和工件编号下载文件。 |
| `GET /api/tasks/{id}/runs/{run_id}/reproduction-package` | `200 application/zip` | 下载指定运行的复现包。 |
| `GET /api/tasks/{id}/events` | `200 EventPage` | 分页读取历史事件。 |
| `GET /api/tasks/{id}/events/stream` | `200 text/event-stream` | 订阅实时事件或按游标续传。 |

`TaskSummary.id` 对应领域的 `task_id`。接口以目标摘要提供 `title`，缺少摘要时使用任务编号。`WAITING_USER` 需要 `waiting_reason`，其它任务状态可省略该字段或返回 `null`。Dashboard 按任务去重，`waiting_confirmation` 统计等待确认目标或方案的任务，`executing` 统计有 `PROVISIONING` 或 `RUNNING` 运行的任务，`queued` 统计有排队作业的任务。

`sandbox_usage.capacity` 是本机共享的沙箱容量，默认值为 1。`used` 统计已占用的名额，包含租约有效的执行作业在容器交接期间保留的名额，以及尚未清理的活动沙箱。同一执行作业和它当前的沙箱只计一次。无活动容器的预留在租约过期后自动释放，仍存活的孤儿容器继续计数。研究作业无需占用沙箱名额。

### 外发授权回读

查询 `GET /api/tasks/{id}/consent` 不触发外发或扣减。任务不存在或已删除返回 404。离线任务返回 `{"state":"offline"}`。有记录时返回当前外发说明、范围标识、UTC 记录时间、已用次数和上限，例如

```json
{"state":"active","scope":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","notice":"允许向测试服务发送对话用于澄清，最多 1000 次请求。","at":"2026-12-14T07:00:00Z","used":1,"limit":1000}
```

当前配置与原范围不符时优先返回 `mismatch`，仍可查看原告知。范围一致时，次数用完返回 `exhausted`，否则返回 `active`。单次操作可消耗多次请求，是否放行由服务端在调用前检查。请求次数与 Token 和费用分开计算。

外发记录分别列出 Research 和 Execution 的用途、数据类别、服务、路径标识和模型。路径标识为端点路径字符串的 SHA-256 前 12 位十六进制字符。它仅供辨别同一服务下的不同配置。服务端使用完整角色配置范围和外发说明计算 `scope`，不包含密钥。计算时保留旧版说明的结尾以兼容已有记录。原先仅授权特定官方文档的任务继续按原告知校验，保留社区检索和已用次数。重新选择模型后按新版告知开放通用 HTTPS 网页读取。目录授权还绑定连接、模型和凭据版本。轮换密钥后，旧凭据的调用会被拦截。

外发范围失配时返回 `mismatch`。可以在原任务[重新选择模型](#模型配置和单次探测)。两个角色都失效时，需分别重选后才能继续外发。原告知和计数保留。未配置 `REPROAGENT_REQUEST_LIMIT` 时，新任务默认 1000 次，已有任务保留原额度。显式覆盖的宿主上限需与建单时的上限一致。

### 任务输入

真实模式下，`POST /api/tasks` 直接建单并记录两个角色选定的模型、外发范围和请求上限。提交 `prompt` 即发送首条消息，空白建单不调用模型。读取可选模型请用 `GET /api/model-options`。建单和克隆都无需先请求授权或重发。旧客户端若传入 `X-ReproAgent-Consent`，范围不匹配时仍会拒绝提交。模式或授权范围不匹配时，追加内容、编辑与确认会返回 `403 outbound_denied`。外发额度不足时，模型与资料调用也会被拦截。离线模式无需授权，默认禁止联网导入 URL。

`POST /api/tasks` 可以带首次描述，也可以先创建空白任务，再向其发送消息。Stub 澄清支持 `目标：`、`实际：`、`预期：` 三种字段，也识别英文 `Goal:`、`Observed:`、`Expected:`。例如，首次描述可用下面的 JSON。

```json
{"prompt":"目标：复现 pandas CSV 类型推断\n实际：id 列读成 float64\n预期：id 列读成 Int64"}
```

建单、发消息、上传和导入在用户输入保存后返回 `201`。建单回执用 `initial_message` 返回首条消息，空白任务无首条消息。任务详情的 `clarification_id` 为当前轮次编号。首次尝试沿用用户消息编号，手动重试分配独立编号，空闲时为 `null`。其余三个端点直接返回已保存的用户消息。需要最新目标的调用方应等本轮结束，再读取任务修订号和目标卡片。

客户端可发送 UUID 请求头 `X-Submission-ID`。建单将它用作任务编号，其他输入将它用作消息编号，存储时去掉连字符。重复提交返回 `409`，回执丢失时按编号回读即可。上传和导入可用 `X-Previous-Input` 指定此前最后一条用户消息编号，空串表示尚无输入。准备期间若有更新的输入，提交返回 `409`。文件校验、存储或链接抓取失败不会打断当前轮。

新输入提交成功时，服务端在同一事务中停止旧轮并登记新轮。手动停止和被新消息打断都会保留已输出的部分正文，消息带 `generation_status=stopped`，尚无正文时不增加空消息。模型失败会保留正文或给出提示，标记 `failed`。这些消息不进入后续模型上下文。目标数据校验失败时只重试一次结构化字段，仍失败则保留原目标。提交前的授权和参数错误仍由原端点返回。

工具模式下，澄清和讨论流直接展示模型正文。目标事实与讨论方向独立更新，仍需用户确认目标和方案。研究进度可包含已完成步骤数和总数。

模型请求遇到连接失败、断流、超时、HTTP 408、429 或 5xx 时，首次请求后最多重试 5 次。每次从 0 到 1、2、4、8、16 秒的对应区间随机退避，并遵守更长的 `Retry-After`。新任务按逻辑请求扣外发次数，原有授权明确要求失败和重试计数的任务仍按次扣减。每次尝试都单独核验授权、租约、Token 和费用预算。主动停止可打断等待，鉴权、配置和额度错误不重试。

手动重试路径中的 `reply_id` 是失败助手消息的 `message_id`，无需重传正文或文件。服务端使用当前模型与目标，把原用户输入作为最新一条交给模型，保留原附件和已导入内容。历史失败记录保留，新助手消息用 `retry_of` 指向对应失败回复。重复重试、正在生成、非失败回复或目标已冻结返回 `409`，跨任务引用返回 `404`。再次失败可对新的失败回复重试。已停止的重试不占用原入口。

目标卡片缺少实际现象或预期时，API 保存当前草稿，任务处于 `CREATED`，并通过助手消息提示补充。目标信息齐全时任务进入 `WAITING_USER(confirm_goal)`。删除仅适用于目标未确认的草稿，目标一经确认，删除请求返回 `409 confirmation_conflict`。草稿删除移除任务及其消息、版本草稿和事件，附件随之失去任务下载入口。

批量发送前用 `POST /api/tasks/{id}/uploads` 逐个暂存文件，返回 `upload_id`，有效期 24 小时，后续上传清理过期数据。用 `POST /messages` 的 `attachment_ids` 一次提交同任务的暂存项。暂存不打断当前对话，整组保存后才开始新一轮。原 `/attachments` 仍可单文件发送。跨消息同名只计最新版本。每个任务通过附件上传的实验输入合计最多 64 MiB、126 个文件，上传超出剩余字节数返回 `413 attachment_too_large`。保留名称（如 `verification.json`）等非法文件名返回 `400 invalid_workspace_input`，文件数量超限或确认时发现历史输入超限返回 `413 invalid_workspace_input`。每个 `TaskMessage` 包含 `attachments` 数组，每个附件包含工件引用和原始文件名。附件下载使用任务及工件编号。

URL 导入支持公开 HTTPS 页面（`web/page`）、GitHub PR 和 Discussion（`github/pull_request` 和 `github/discussion`），继续支持 GitHub Issue（含 `#issuecomment-...`）和 Stack Overflow 问题或指定回答（支持 `/a/<id>` 与问题页上的回答链接）。`TaskMessage.text` 保存平台返回的正文，Stack Overflow 返回 HTML，客户端渲染时按不可信内容处理。`source` 包含原始链接、平台和资源类型，以及平台提供的作者、标题。链接格式或所属讨论不匹配时返回 `400 unsupported_url`，平台内容无法读取时返回 `502 import_failed`。

### 公开材料

有相应外发权限的任务可在研究阶段按需获取公开仓库或文件。`POST /imports` 用于导入讨论内容。确认目标时会固定已导入的消息引用，研究和缺料分析可读取最近三条导入记录的来源和脱敏正文（每条最多 12,000 字符）。正文仅供参考，链接指向的文件经下载、检查并选入方案后才进入实验。直接提供公开 HTTPS 地址即可让 Agent 考虑将文件用于实验。

- `GET /api/tasks/{id}/research/versions` 的 `input_requests` 按更新时间倒序列出本任务操作。每项包含 `key`、脱敏来源、目标、用途、状态、传输字节、耗时及错误。已完成操作还包含解包大小与快照摘要，Git 操作记录真实提交。只打印诊断且未产生文件的处理任务也可成功，此时没有快照摘要或解包大小，不能选作实验输入。
- `POST /api/tasks/{id}/research/inputs/{key}/cancel` 取消一项未完成操作，返回对应记录。重复取消幂等，未知或跨任务请求返回 404，已完成或已失败返回 409。任务本身可继续研究。
- `verification_oracle.public_inputs` 只列出实际选入实验的材料。`archive` 为冻结的树，`file_manifest` 为逐文件清单，`recipe` 和 `parents` 记录下载或处理过程。仅查阅的材料不会自动进入复现包。
- 当已批准实验受缺失材料阻塞，且目标、判据、环境、权限、候选、预算与原输入保持不变时，系统可追加材料并自动创建新版和新运行。研究历史保留 `base_version`、`source_run_id` 与每版的 `run_ids`。客户端以最新任务修订和实际运行状态为准。涉及验收目标、判据或权限调整的方案仍走人工确认。

### 暂停、恢复与取消任务

任务详情的 `controls` 给出 `allowed_actions`、`pending_action`、`resume_stage`、公开的 `checkpoint` 和待处理的 `retention_policy`。以最新详情判断可操作项。向 `/api/tasks/{id}/pause`、`/resume` 或 `/cancel` 发送 POST，后两者使用相同的任务路径前缀。示例为暂停修订 7 的任务。

```json
{"command_id":"pause-01","expected_revision":7}
```

若仍在排队，返回 200 和 `PAUSED`。Worker 已领取时可先返回 202，示例如下。此时仍可能产生费用，等待阶段结果持久化再显示已暂停。任务状态通过事件或读取详情更新。

```json
{"task_id":"t-1","revision":7,"status":"RESEARCHING","waiting_reason":null,"controls":{"allowed_actions":["cancel"],"pending_action":"pause","resume_stage":"RESEARCHING","checkpoint":null,"retention_policy":null}}
```

- 恢复需新的命令编号和暂停后的修订。断点保留 24 小时，`expires_at` 为 Unix 毫秒。`dispatch` 从排队位置继续，`publication` 直接发布已保存的阶段结果。断点失效或工件缺失时返回 200 和 `WAITING_USER(recovery_uncertain)`，等待人工决策。授权范围变更时恢复返回 403 `outbound_denied`，仍可取消。
- Worker 租约过期后，恢复继续沿用原作业和运行编号。已有发布标记时请求暂停返回 202，待沙箱回收和检查点核验后进入暂停。完整检查点只补做发布并校验工件摘要。已有结果但标记缺失或摘要不符时，即使重新入队或再次暂停也转入恢复审批，显示原因及 `job_id`、`operation_id`。
- 取消可另传 `"retention_policy":"retain_until_ttl"`，默认 `destroy_on_stop`。无活动作业及资源时返回 200 和 `CANCELLED`。正在等待 Worker 退出、租约失效或 Supervisor 回写时返回 202 和 `CANCELLING`。失联和超时强制销毁。历史报告和证据保留。
- 同任务、同动作、同编号和内容的重试返回原响应，包含最初的 202。改内容复用编号返回 409 `idempotency_conflict`，终态操作返回 409 `invalid_transition`。旧修订返回 409，例如 `{"detail":{"code":"stale_revision","message":"任务已变化，请刷新后重新核对。"}}`。

### 研究失败与恢复

模型暂时不可用时沿用统一退避策略。检索无结果、需要补充信息、待审批或预算不足各有对应状态。技术失败后读取 `GET /api/tasks/{id}/research/versions` 返回的 `failed_job_id` 和 `recoverable`。

- `POST /api/tasks/{id}/research/jobs/{job_id}/retry` 提交 `command_id`、`expected_revision` 和 `goal_version`。回执为 202，带新作业编号。服务端复用原输入及有效阶段结果，保留原账本。
- `POST /api/tasks/{id}/research/versions/{version}/revalidate` 额外提交 `failed_job_id` 和 `draft_version`。只有失败轮引用的同目标旧稿可重新校验。校验通过的候选生成新草稿，必须再次确认执行。

两个操作都检查任务修订和原外发范围。相同命令重放得到原回执，过期请求返回 409。作业恢复不会自动追加预算。

### 目标草稿编辑

`PATCH /api/tasks/{id}/goal` 要求 `expected_revision` 使用当前任务修订号。原有的 `goal`、`observed_behavior`、`expected_behavior` 仍接收文本。一次可只改一个字段，或同时编辑环境、步骤、约束、验收项、研究模式和预算。例如

```json
{
  "expected_revision": 3,
  "environment": [{"name":"Python","value":"3.12"},{"name":"pandas","value":null}],
  "reproduction_steps": ["读入 sample.csv","检查 id 列类型"],
  "constraints": [],
  "acceptance_criteria": ["id 为 Int64","空值仍为空"],
  "research_mode": "specified",
  "specified_solution": "在 read_csv 中指定 dtype",
  "budget": {"max_search_rounds":3,"max_iterations":2,"max_execution_ms":120000,
             "sandbox_ttl_ms":300000,"max_tokens":20000,"max_cost_usd_micros":null}
}
```

- 省略或顶层为 `null` 的字段保留原值。列表按顺序整体替换，空数组清空列表，验收项必须至少一项。环境名称唯一，列表中的 `null` 和环境值 `null` 表示未知。相同事实沿用等级与出处，重复文本按出现顺序逐条匹配。变更的事实由服务端关联本次编辑消息，客户端不能提交等级或来源。
- 显式验收项返回 `independent_acceptance: true`，此后修改预期不会连带替换验收。旧版自动生成的验收仍跟随预期。指定模式与非空核心方法一起提交，切回 `auto_discover` 自动清除方法。预算整组提交，时长使用毫秒，费用使用微美元，零额度与未设置费用上限含义不同。
- 成功返回 200 和新版目标卡，任务修订号递增，确认前重新读取任务。无有效改动字段、非法组合或越界值返回 422。旧修订返回 `409 stale_confirmation`，冻结后尝试编辑返回 `409 confirmation_conflict`。冲突后重新读取并审阅。

### 人工审批与追加预算

`max_record_bytes` 为每个任务的 Agent 运行记录上限，新任务默认 2 GiB。账单的 `record_bytes` 统计完整命令日志（含命令头和分隔符）、持久化工具输出及上下文归档，跨运行累计。重复引用不会重复扣减，附件、依赖、独立验证材料和导出包另占宿主空间。写入将超过额度时保留已收集的日志，等待追加后从同一输出流继续。历史快照的缺省字段不参与重新计算哈希。

`GET /api/tasks/{id}/approvals` 返回待决、已决、过期和已失效的记录。包含 request_id、source、revision、reason、到期时间（Unix 毫秒或 null）、冻结版本、证据、范围差异、预算及 allowed_actions。研究阶段桥接请求沿用作业上下文编号。新登记的桥接请求在 `current_budget` 记录登记时的有效预算，包含已批准的追加。`requested_budget` 是请求方提交的拟议额度。客户端按允许动作展示按钮，关闭弹窗不提交。

向 `POST /api/tasks/{id}/approvals/{request_id}/decision` 提交 `{"command_id":"decision-01","expected_revision":4,"action":"deny","reason":"不再追加预算"}`，成功返回 200，示例片段为 `{"status":"resolved","decision":"deny","allowed_actions":[]}`。同一意图重试使用相同标识和内容。不同内容复用标识返回 409 idempotency_conflict，旧版本、已处理、过期、动作越界分别为 stale_revision、approval_resolved、approval_expired、invalid_transition。跨任务返回 404。涉及继续执行的决议必须匹配外发范围，范围变化返回 403。

- 当前运行的预算不足时，`source=budget_exhausted`，`offer` 包含维度、原上限、拟议上限和审批所绑定的运行身份摘要。只提交 `{"command_id":"more-01","expected_revision":4,"action":"extend"}` 或将动作改为 `deny`。无需填写理由，不允许替换服务端提案。默认翻倍，至少覆盖待执行操作，受支持范围约束。
- 澄清、研究、执行或验证进行中，审批期间保留活动状态。界面轮询审批列表，不依赖 `waiting_reason`。批准后沿用相同的作业、运行、沙箱及账本。拒绝停止当前运行。租约丢失、澄清被替换或任务修订变化后原请求失效。审批没有独立倒计时。
- 外发上限按任务累计，最高 2147483647 次。缺少外发额度时，链接导入会在访问上游前返回 403 和 `request_limit_exceeded`。浏览器等待明确同意后继续该次提交。空闲任务的 `request_budget.restart=false`，批准不会主动发送历史消息。
- 旧版已退出作业没有可恢复的现场。其待决记录继续支持原 `limits` 或 `request_limit`，也可以直接同意系统建议。若需重新开始，审批明确提示。仅旧版重启路径返回 `resumed_run_id`。缺少有效费率时，增加费用上限无法代替计价配置。
- recovery_uncertain 允许 retry 或 abandon。重试沿用已确认版本，会产生新的消耗。放弃终止任务。
- `sandbox_operation` 表示当前候选沙箱的一次操作。升级前已停用的连接所发起的待决操作标记为 `superseded`，不能再批准。等待期间任务保持 `EXECUTING`，客户端轮询审批列表。可通过本任务的工件下载接口核对所附补丁。`allow` 仅允许当前作业在有效期内领取一次，不能扩大权限。`deny` 与任务转入 `FAILED` 同时提交。重启 API 可按原请求回读。Worker 失联且没有可验证的发布断点时进入恢复决策，旧许可不能用于新运行。
- 涉及变更执行范围或预算时，任务进入 `WAITING_USER(plan_change)` 并撤销原作业。审批记录可在重启后回读，等待用户 `request_revision` 或 `deny`。拒绝后终止本次任务，已冻结记录保留。换版在同一事务中保存新草稿，先发布带新版引用的 `goal.updated` 或 `plan.updated`，再发布 `task.status_changed`。研究阶段，包括执行受阻后的补研，重新打开目标审阅。执行阶段重新打开资料包审阅。决议本身不授权变更。
- 执行中要求换版后，任务进入 `WAITING_USER(confirm_package)`。`package_version` 保留上次冻结包，`GET /plan` 返回待审阅的更高版本。客户端清空旧勾选，核对目标和新版引用。早期换版缺少新版事件时，按 `GET /research/versions` 中相同任务修订、`confirmable=true` 的草稿核对完整引用。旧稿确认返回 409，显式确认新稿后才创建新运行，旧包及运行归属不变。

### 确认和错误响应

研究结果区分 `reviewable`（可审阅）、`not_found`（本轮无解）、`needs_input`（待补充）、`budget_exhausted`（待预算授权）、`analyzed`（完成分析，无需补研）和 `failed`（技术失败）。任务摘要提供最近状态 `research_status`。研究明确无解时返回 `not_found`。无解与待补充使用 `WAITING_USER(research_followup)`。无法取得有效模型结果或全部候选引用无效时，任务进入 `FAILED`。

使用 OpenAI 兼容研究模型时，Worker 按 Run 汇总环境准备、基线、候选、独立验证及基础设施失败。部分候选成功时保留原裁决。研究模型接收脱敏的阶段、错误类型、可用退出码、断言差异及尝试摘要。研究模型可按需分片读取本次独立验证的脱敏输出、验收代码及已提交的补丁。执行 Agent 的原始命令日志留在运行记录中。`/research-outcome` 的 `source_execution` 给出 `run_id`、首个失败的类型和可选 `attempt_id`，尚无尝试时该字段为空。

模型结束自动分析时，`analyzed` 的 `warnings` 提供原因及建议，任务进入 `WAITING_USER(research_followup)`。助手在研究对话中说明失败原因，用户可继续提问或要求调整方案。原运行保留自己的状态、报告和证据。需要补充信息时读取 `questions`。补研可完整修订方案，所有修订均需在 `WAITING_USER(confirm_package)` 重新确认。变更目标、验收标准或指定方法仍需确认新版目标。

补研共用任务预算。实时作业在调用前等待追加，保留本轮作业编号和执行来源。若用户主动提交的反馈正在等待追加预算，批准后继续处理这次反馈。

初次研究预算为零时不调用研究服务，指定方案也需要先授权预算。检索轮次用尽后，如模型预算和授权仍有效，可基于已有证据分析运行失败。部分来源失败但仍有可执行方案时保留审阅。审阅页同时展示研究结果中的追问与警告。无可读草稿时 `/plan` 返回 404，具体原因以研究结果为准。使用下文的补研命令追加条件。

研究版本接口的 `trigger_notice` 提示旧方案中与断网复现冲突的准备步骤。`analyzing_execution` 表示正在核对执行失败，期间可以编辑消息，分析完成后再发送。`can_continue` 表示允许继续讨论该轮结果，兼容历史上分析后已结束的任务和本轮研究技术失败的任务，仍需匹配目标版本、任务修订号和外发授权。讨论可以引用同一目标下的最近历史草稿，不能直接执行归档版本。仅调整复现步骤时保持已确认目标。

实验环境由执行 Agent 在准备阶段安装依赖。复现命令在已准备的 Python 环境中断网运行。提交、重新校验和确认方案时检查重复创建虚拟环境、安装依赖等常见错误，要求研究 Agent 修订命令。修复阶段仍可按批准的来源安装新版本。

真实研究通过 `research.progress` 的 `round` 通知环境预检和重新规划。只读环境探测会产生 `kind=tool`、`tool=inspect_environment` 的审计事件，事件不含镜像和包清单。预检未通过且重新规划仍有冲突时，研究结果为 `needs_input`，原因见 `questions`，不生成可执行草稿。需要下载官方 Python 镜像时，`warnings` 提示待拉取的镜像，`execution_scope.setup_network_hosts` 列出 `docker.io`。执行时仅在缓存未命中时拉取。镜像和 Python 依赖的准备权限分开处理。

新方案的 `execution_scope.experiment` 为显式授权。字段缺失时沿用旧路径。新方案的 `setup_network_hosts` 只能为空或包含单个 `docker.m.daocloud.io`，仅可拉取该域名下的 `library/python`。离线目标要求两个来源列表都为空。

| 字段 | 含义 |
| --- | --- |
| `version`、`identity` | 新方案为 3、`container-root`，仅限准备和候选实验。已确认的版本 2 沿用原授权 |
| `sources` | `pypi` 与 `debian-bookworm` 的无重复子集，默认空。版本 3 对应 `pypi.tuna.tsinghua.edu.cn` 和 `mirrors.tuna.tsinghua.edu.cn`，版本 2 沿用 PyPI 官方站和 deb.debian.org |
| `variables` | 允许的非敏感变量名，最多 24 项，禁止控制解释器和凭据的名称 |
| `max_requests`、`max_bytes`、`max_seconds` | 同一作业累计，默认 1024 次、2 GiB、3600 秒，策略上限 2048 次、8 GiB、3600 秒 |

`environment_spec.dependencies` 描述原始环境。`fixed_dependencies` 保存修复也不得改动的 Python 包精确版本，解释器使用 `python_version`。授权范围内的试装无需重复确认。作业内提高下载额度使用 `budget_exhausted`，保持已批准的来源。更换来源仍需重新审阅。基线与候选可各有 `environment_lock`。纯环境修复的 `patch` 可为空。报告按尝试编号返回 `environment_changes`。ZIP v2 的 `baseline_lock`、`candidate_lock` 及对应的 SHA-256 保存两套环境。无完整重建条件时 `replayable=false`。

以下准备期域名表仅适用于缺少实验策略的旧任务。


| `execution_scope.setup_network_hosts` | 方案确认后允许的准备行为 |
| --- | --- |
| `[]` | 仅用本地镜像和本地 wheel |
| `["docker.m.daocloud.io"]` | 仅从 DaoCloud 拉取指定的 Python 镜像 |
| `["pypi.tuna.tsinghua.edu.cn"]` | 从清华镜像解析并下载经哈希校验的 wheel |
| `["docker.io"]` | 可拉取指定的官方 Python 镜像，依赖仍取自本地 |
| `["pypi.org", "files.pythonhosted.org"]` | 使用缓存镜像，允许解析并下载 `environment_spec.dependencies` 及传递依赖的 wheel |
| 一个镜像仓库与一组 wheel 源 | 允许上述两类下载 |

目标要求离线时，域名列表必须为空。官方 PyPI 两项必须成对出现，不能与清华源混用。申请 wheel 源时方案须声明依赖。其他域名或重复项无法通过预检。方案确认使用现有的 `reviewed`、`expected_revision` 和候选 ID，任何依赖或权限变更均需重新确认。实际实验容器和回放始终断网。

可回放的真实 Worker ZIP 保留 `schema_version=1`。新增 `run-manifest.json` 的 `environment_lock`，记录 `interpreter`、`version` 与实际选中版本的 `packages`。文件摘要由 `wheel_sha256` 记录。旧包可缺省该字段。默认不附带镜像。

两阶段确认均提交 `reviewed`（含 `object_id`、`version`、`content_hash`）和读取任务时取得的 `expected_revision`。目标确认的 `object_id` 来自目标卡片的 `goal_id`，方案确认的 `reviewed` 对应 `PlanDraft.reference`，还需提交非空的 `selected_candidate_ids`。后端根据已审阅内容校验并固化正式方案包，返回任务详情和绑定正式版本的 `Confirmation`。按钮与明确的对话确认遵守同一版本校验，确认渠道由服务端记录。对话确认将 `reviewed` 和 `expected_revision` 放在消息端点的 `reviewed_goal` 中，并提交明确的 `text`，例如「确认目标」。消息端点仍返回 `TaskMessage`，客户端读任务详情或监听 `task.status_changed` 获取确认结果。缺少审阅上下文的确认文字会作为普通消息保存，并提示审阅当前版本。澄清或目标修复期间，目标编辑和确认均返回 `409`。客户端应在更新完成后重新展示最新版本，等待用户重新确认。附带新条件的消息按补充信息处理。

任务或所需资源不存在时，返回 HTTP 404 和 `detail.code = "not_found"`。例如，在报告发布前读取报告。确认的版本、摘要或修订号已变化时返回 HTTP 409 和 `stale_confirmation`，前端重新读取详情并请用户审阅。当前状态或选择无法完成确认时返回 HTTP 409 和 `confirmation_conflict`。业务错误采用 `{"detail":{"code":"…","message":"…"}}`。字段验证失败保留 FastAPI HTTP 422 的 `detail` 数组。

下载响应通过 `Content-Disposition` 提供文件名。使用 API 返回的资源编号下载。单工件必须属于请求中的任务，复现包必须属于请求中的任务及运行。Worker 发布报告后可通过 `report.ready` 中的运行编号读取报告，再发现工件与复现包。报告 JSON 的 `attempts[].patch`、`attempts[].artifacts` 和各候选的验证证据都能按引用下载，包括未成为主裁决的候选。报告未发布、工件不属于当前任务或工件已缺失时返回 404。

### 故障判断

目标卡的 `observed_behavior` 可以填写自然语言现象。真实 Worker 将触发命令、退出码、环境、问题现象、预期行为及 stdout、stderr 各自末尾至多 4096 个字符交给 Execution 模型。命令输出被沙箱截断时直接记为 `INCONCLUSIVE`。每个新 Run 独立判断，沿用任务请求额度和账单。

第二阶段生成的新方案在 `verification_oracle.failure_assertions` 中返回空数组，表示故障断言将在第三阶段根据实际复现结果生成。研究脚本只负责修复后的验收和回归。已确认的历史方案和离线案例若含有非空的故障断言，仍按原约定执行。

报告 JSON 在 `replay.observed_behavior` 中保留原描述。`replay.failure_assessment` 记录 `decision`、`reason`、从 1 开始的 `step`、`exit_code`、`stream`、原文片段 `excerpt` 和首次日志引用 `evidence`。新方案的故障特征通过复核后还包含第二份日志引用 `confirmation`。独立断言 `observed_failure` 的结果和证据见 `baseline_reproduction.assertions`。复核失败时保留日志和阶段说明，未冻结的候选特征不会传给修复模型。

| 判断 | 运行结果 |
| --- | --- |
| `same` | 新方案在全新沙箱中复核。触发步骤、退出码、输出流及选定片段均匹配后才冻结基线并开始修复。两次结果冲突时返回 `INCONCLUSIVE`。 |
| `different` | 有证据表明实际结果与目标不同，返回 `NOT_REPRODUCED`，不尝试修复。 |
| `uncertain` | 无法判断、模型回复无效或所引片段无法核对，返回 `INCONCLUSIVE`，保留证据，不冻结基线。 |

### 主动补研与版本回读

研究页发送 `POST /api/tasks/{id}/research/messages`，提交 `command_id`、`expected_revision`、`goal_version`、`text` 及可选的 `citation`、`attachment_ids`、`url`。返回 202 和作业号。保存消息与撤销原研究租约在同一事务完成。Worker 判断追问、补研和目标修改，存在歧义时先答复，再由用户点选方向。目标版本与实验输入须经审阅后生效。原执行受阻回流保留专用流程。

`GET /research/versions` 包含 `active_job_id` 和本轮的 `options`。启用 `clarifications=true` 的 SSE 连接还接收临时 `research_live` 帧，按任务修订和作业号匹配。公开步骤和终态可回放，临时摘要和流式答复不进入事件库。

明确要求补研时仍可用 `POST /api/tasks/{id}/research/feedback`。下例中的版本引用需原样取自当前任务和草稿。

```json
{"command_id":"feedback-1","expected_revision":4,"goal_version":{"object_id":"goal-a","version":1,"content_hash":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"},"draft_version":{"object_id":"plan-goal-a","version":1,"content_hash":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"},"feedback":"保留第一项，再找兼容 pandas 1.5 的方案","keep_candidate_ids":["a"]}
```

- 审阅中传 `draft_version`，无稿追问时改传最近 `research-outcome.job_id` 作为 `research_job_id`。200 回执示例为 `{"task_id":"a","revision":5,"status":"RESEARCHING","waiting_reason":null,"job_id":"job-1"}`。不够预算时进入 `WAITING_USER(budget_exhausted)` 并保留补研意图，批准追加后再入队。
- 受理时把本次反馈原文作为用户消息写入任务对话，可通过 `/messages` 回读，并发出 `message.added`。等待追加预算时也会记录。受理后旧稿失去确认资格，发布前 `/plan` 返回 404。同一命令重试返回原回执，只保存一次反馈，异参重试返回 409 `idempotency_conflict`。过期修订返回 409，例如 `{"detail":{"code":"stale_revision","message":"任务已变化，请刷新后重新核对。"}}`。外发范围变化返回 403。保留候选不等于授权执行。
- 要修改目标、指定方法或验收语义，使用同一命令并传 `"action":"revise_goal"`。创建新目标草稿并保存反馈到对话，返回 `WAITING_USER(confirm_goal)`，需编辑并重新确认。该路径不扩大预算。
- `GET /api/tasks/{id}/research/versions` 返回当前修订、已确认的 `goals`、带 `confirmable` 的历史 `drafts` 和正式 `packages`。修订草稿的 `base_version` 指明对照版本，执行失败回流时另有 `source_run_id`，应对照该运行实际使用的资料包。每项包含 `package` 的真实勾选、判据和执行权限及其关联 `run_ids`，按版本倒序。未找到任务返回 404。

### 任务预算和账单

`GET /api/tasks/{id}/budget` 返回任务总上限 limits、已用 used、未结算预留 reserved、剩余 remaining、耗尽维度 exhausted 及逐笔 charges。可用 `?run_id=run-01` 只筛选明细，任务总额始终包含澄清、研究和历次运行。任务或所属运行不存在返回 404，例如 `{"detail":{"code":"not_found","message":"The run does not belong to this task."}}`。运行前的 run_id 为 null。

以一笔模型结算为例，响应片段为 `{"category":"model","status":"settled","measurement":"actual","amounts":{"tokens":27,"cost_usd_micros":null,"search_rounds":0,"iterations":0,"execution_ms":0}}`。reserved 为未结算，estimated 表示含估算并由 estimate_basis 解释。已发出请求且无报价的模型费用为 null。外发授权在调用供应商前拒绝请求时，该笔结算保留记录，Token 和费用均为 0。金额为微美元，时间均为毫秒，reserved_at 与 settled_at 为 Unix 毫秒。计算记录分列 download_ms、scheduling_ms 和 elapsed_ms。调度耗时自本次作业入队或恢复可领取起算，到 Worker 领取截止。elapsed_ms 是工作流墙钟耗时，包含其内部模型耗时。

任务目标草稿可调整预算，确认后沿用冻结目标和明确批准的追加，不按每个 Run 重置。授权中的外发次数另行限制。每个候选在克隆沙箱前预扣首轮迭代。OpenAI 兼容接口按执行模型决策次数扣减 `max_iterations`，包括纠错和最终提交。同一轮的多个工具调用合计一次，首轮不重复扣减。全部候选以及同一任务的重跑共用余额。预算不足时转入 WAITING_USER/budget_exhausted，审批显示触发的预算维度。Token 或已设上限的费用余额为 0 时，下一次公开检索或资料读取也会暂停。用完最后一轮检索后，仍可在剩余模型预算内处理已取得的资料。草稿澄清不足时可先编辑目标预算。

如果 Worker 租约过期，已有绑定作业编号的预算记录且尚无可发布检查点，等待 Supervisor 销毁该作业的全部沙箱后，任务转入 WAITING_USER/recovery_uncertain。已结算项和未结算预留留在原账单，等待人工核对。迟到的 Worker 用量仍可对原预留结算。未结算预留存在时，审批重试保持阻塞。

供应商用量暂时不可查时，可通过 `POST /api/tasks/{id}/budget/reservations/{reservation_id}/reconciliation` 确认按原预留金额核销。提交 `command_id`、`expected_revision` 和非空 `reason`。任务须处于预算或恢复决策、失败或取消状态，原作业已失败或取消，且任务无排队或运行作业和活动沙箱。接口返回原账单项，`status` 为 `settled`，`measurement` 为 `estimated`，`reconciliation` 记录原因与核销时间。原费用未知时金额继续显示为 `null`。

核销独立于审批，恢复任务仍需单独提交原审批决议。同一请求可用相同的 `command_id` 重试。其他任务的预留返回 404，修订过期、已结算或仍有活动负载返回 409。若 Worker 后续提交用量，同一笔账单以该用量更新一次，`reconciliation.worker_settled_at` 记录更新时间并保留人工核销原因。

桥接审批中的预算追加提案随新版草稿一起审阅，沿用追加预算的额度校验。确认新版前，任务仍使用现行额度。确认新版时在同一事务内核对已结算用量、更新任务预算并入队。

### 运行历史与归档证据

`GET /api/tasks/{id}/runs` 按创建时间倒序返回 Run 摘要，同一毫秒按写入顺序倒序。无运行返回 `[]`，任务不存在返回 404。摘要提供 run_id、kind、status、created_at、updated_at、verdict、原始确认编号、冻结目标与资料包版本、所选候选 ID，以及报告与复现包引用。历史数据没有版本或确认来源时对应字段为 null。正在执行的 Run 不提前公开结果。

`GET /api/tasks/{id}/runs/{run_id}` 在摘要基础上提供冻结候选、引用来源、主验证结果、按尝试列出的补丁、日志和验证断言。每条 attempts 记录包含 attempt 与 verification，按 baseline_id 和 attempt_id 配对。顶层 artifacts 按工件 ID 汇总去重，包含报告和 ZIP。示例片段为 `{"run_id":"run-01","status":"FINISHED","selected_candidate_ids":["fix-a"],"verdict":"INCONCLUSIVE"}`。跨任务或不存在的 Run 返回 404，例如 `{"detail":{"code":"not_found","message":"The run does not belong to this task."}}`。

工件保留 artifact_id、sha256、size_bytes。available 为 false 时，unavailable_reason 可能为 missing、unreadable 或 mismatch。可用性只检查索引、文件能否打开和大小，不在列表请求中重算整个文件的摘要。归档摘要仍可读取。下载沿用原报告、工件和复现包路径。

报告页的 `?run=<run_id>` 固定本页读取的运行。移除参数即跟随最新运行。选择历史记录不会修改任务、授权、作业、事件或 `/progress` 的最新运行语义。

### 重跑和克隆

`POST /api/tasks/{id}/runs/{run_id}/rerun` 接收任务修订、独立命令编号和来源运行的正式资料包引用。用历史查询返回的引用替换示例值。

```json
{"expected_revision":8,"command_id":"repeat-1","package_version":{"object_id":"plan-a","version":2,"content_hash":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}}
```

任务及来源运行已结束、资料包仍为当前确认版本、判据和输入可校验、授权及余额有效时返回 201。回执包含 `task_id`、`run_id`、`source_run_id`、`package_version`、`revision`。新运行的 `kind` 为 `rerun`，使用原任务总账，按新 Run 独立记录消耗及工件。耗尽、未结算、活动负载或失效判据返回 409 `invalid_transition`，外发授权失效返回 403。

`POST /api/tasks/{id}/clone` 按已确认目标创建新任务。若从报告发起，同时传入 `source_run_id` 和 `package_version`，服务端核对三者关联。只按目标克隆时可用以下请求。

```json
{"command_id":"copy-1","expected_revision":8,"goal_version":{"object_id":"goal-a","version":1,"content_hash":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"}}
```

克隆直接创建独立草稿，记录当前默认模型和外发范围，不调用模型。201 回执提供新 `task_id`、`revision` 和来源 `origin`，任务详情可回读来源。新目标从 v1 开始，等待确认，使用当前默认预算，账单为空。从报告克隆时，复制该运行的正式资料包中冻结的用户附件版本。仅按目标克隆或资料包未保存输入清单时，读取目标确认事务中冻结的用户附件版本。旧目标确认记录没有附件快照时，沿用确认时间筛选。克隆时重建消息和附件编号。失效或损坏的文件名列入 `origin.skipped_inputs`，需重新上传。历史运行、报告、审批、执行权限和原外发授权留在原任务。

两条命令中，同一意图重试返回原 201 回执，独立意图需换编号并使用最新任务修订。克隆完成后，重试只读原回执。新克隆使用提交时生效的配置。跨任务引用返回 404，异参复用编号返回 409，例如 `{"detail":{"code":"idempotency_conflict","message":"同一命令编号不能用于不同内容。"}}`。

### 历史分页和 SSE

历史查询的 `limit` 为 1 到 100，默认 50。首页可省略 `cursor`，按 `seq` 升序返回。后续请求原样传回 `next_cursor`，该字段为 `null` 时已到末页。`cursor` 是任务内的不透明字符串。

历史 `items` 与 SSE 默认 `message` 事件的 `data` 使用同一 `TaskEvent` 联合类型。信封字段为 `event_id`、`seq`、`task_id`、可选的 `run_id`、`type`、`timestamp` 和 `payload`。时间使用带时区的 ISO 8601 字符串，服务端统一为 UTC。任务级事件可省略 `run_id` 或返回 `null`，运行级事件必须提供 `run_id`。

| `type` | `payload` | 客户端行为 |
| --- | --- | --- |
| `task.status_changed` | `status`、`waiting_reason`（可选）、`revision` | 同步任务状态和修订号。 |
| `model.changed` | `role`、`revision` | 重新读取任务模型与授权。该版本仅用于模型选择。 |
| `message.added` | `message_id` | 读取当前对话消息。 |
| `goal.updated` | `version`（`VersionRef`） | 刷新目标卡片详情。 |
| `research.progress` | `job_id`、`stage`（`research`）、`kind`、`summary`，工具审计另有 `tool` 和 `outcome` | 研究工具审计、来源、降级、无来源及检索失败。`round` 显示补研轮次，`feedback_summary` 显示新增、保留及排除数量。任务级事件，`run_id` 为 null。 |
| `plan.updated` | `version`（`VersionRef`） | 刷新方案草案详情。 |
| `research.outcome` | `job_id`、`status` | 研究结束但没有发布可执行草稿时，读取研究结果。发布草稿时由 `plan.updated` 通知。 |
| `execution.stage_changed` | `stage`、`status`（`RunStatus`） | 更新该运行的执行阶段。 |
| `log` | `message`、可选的 `channel` 和 `activity` | 追加该运行的日志片段。结构化系统日志可同时更新执行时间线。 |
| `report.ready` | `report`（`ArtifactRef`） | 使用信封的 `run_id` 读取报告。 |

研究进度只公开固定摘要和允许的工具名、结果枚举。历史分页和 SSE 共用同一套校验规则，支持 `update_goal_facts`（更新目标信息）、`set_direction`（确定讨论方向）和 `update_plan`（更新计划）的审计事件。工具调用期间租约过期仍保留审计记录，普通进度和草稿仅在租约有效时发布。旧版无运行编号的系统日志仅在符合研究工具审计格式时读为 `research.progress`，保留原事件编号、顺序和时间，无法回填的 `job_id` 为 null。执行日志仍要求有效运行编号。

执行系统日志在 `payload.activity` 中提供可选的 `ExecutionActivity`。历史分页与 SSE 使用同一条持久化记录。旧任务没有该字段时仍能查看原始日志和已记录的阶段切换。

- 在同一 `run_id` 内按 `group_id` 分组。准备环境、复现基线每次重新进入都单独记录。一个方案的修复、自测与独立验证共用 `attempt_id` 作为组号。阶段记录可携带 `candidate_id`、`candidate_title`、从 1 开始的 `candidate_index` 和已选方案数 `candidate_count`。仅复验时 `recheck` 为真。
- `kind` 表示操作类型。同一调用的开始和结果共用 `step_id`，允许并发、单条通知或只有开始记录。状态包括 `started`、`completed`、`warning`、`denied`、`failed`、`skipped` 和 `info`。未知操作仍可显示 `message`。命令可记录 `elapsed_ms` 和 `exit_code`，退出码不决定复现或修复是否成功。
- `baseline_result` 和 `attempt_result` 描述实际结果，可附带 `passed`、`total` 和 `verdict`。生成报告的日志使用 `stage=report`，不增加 `ExecutionStage` 枚举值。报告以 `report.ready` 为发布信号，最终结论以报告为准。
- 工具审计保留操作名和结果。进度事件不附带完整命令、环境变量值、文件内容或命令输出。日志仅摘要列出变更。可选的 `log_artifact_id` 用来关联报告内的命令记录。报告发布后，工作台按本次运行的基线或匹配的方案与尝试编号查找工件，按需校验并展示输出和补丁。
- 执行工具获准后，后端根据工具参数、命令结构和已确认的资料包生成 `message`，不调用模型。命令中的文件名仅在与已知路径匹配时显示，依赖版本仅展示已声明的条目。修复时从工作区根目录执行的 `exec_cmd` 若与唯一一条复现命令的参数逐项相同，摘要会标出该步骤的序号。内联 Python 仅分析语法，复杂 Shell 表达式和未知工具保留通用说明。摘要描述调用内容，运行结果以同一 `step_id` 的后续状态为准。回放沿用原事件中保存的摘要。

```text
id: evt-101
data: {"event_id":"evt-101","seq":101,"task_id":"task-1","type":"plan.updated","timestamp":"2026-12-08T06:12:00Z","payload":{"version":{"object_id":"plan-1","version":4,"content_hash":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}}}

```

SSE 的 `id` 等于 `event_id`，客户端可通过标准 `message` 事件接收 JSON。自动重连时优先采用 `Last-Event-ID`，也可用 `after_seq` 请求同一任务内 `seq` 严格大于给定值的事件。游标无法在该任务下解析时返回 HTTP 400 和 `invalid_cursor`。无游标时从该任务最早的事件开始。服务端空闲约 15 秒发送 SSE 注释心跳。历史分页与 SSE 可覆盖同一事件，客户端合并后按 `seq` 排序，按 `event_id` 去重。`seq` 在单个任务内可能跳号。

在同一连接增加查询参数 `clarifications=true` 可接收名为 `clarification` 的 SSE 事件。它们没有 SSE `id`，不进入历史，也不推进持久事件游标。每次订阅先发送当前轮的完整快照或空闲通知。

| `kind` | 处理方式 |
| --- | --- |
| `idle` | 仅含任务编号和类型。若本地仍显示生成中，回读消息和目标。 |
| `snapshot` | 用 `text`、`reasoning`、`stage` 和 `steps` 替换本地进度。慢客户端也可能收到新快照。 |
| `stage`、`text`、`reasoning` | `value` 分别为阶段名称、正文增量和模型提供的可展示摘要增量。 |
| `end` | 按 `status`（`completed`、`stopped`、`failed`）收尾，使用 `reply` 中的已保存消息替换临时回复，无正文时可为空。更新目标时附带新卡片引用 `goal_version`，便于及时重新审阅。 |

除 `idle` 外，每帧都带 `task_id`、`turn_id`、`reply_id`、`revision` 和轮内 `seq`。用轮次和序号去重，序号不连续时重新订阅以获取快照。自动重试期间通过 `stage` 提示等待时长和次数。若传输中断前只生成了部分正文，收到新内容时用同轮 `snapshot` 替换旧片段。已完整展示的正文保留，后续只请求目标字段。正文最终通过消息接口回读，模型摘要只在实时通道提供。新回复的 `generation_steps` 可回读处理步骤，在未收到摘要或刷新后展示。

## 新任务默认配额

`GET /api/settings/defaults` 返回 `revision`（初始为 1）、`budget` 和 `resources`。用当前修订号提交 `PUT /api/settings/defaults`，成功返回 200 和递增后的版本。例如

```json
{"expected_revision":1,"resources":{"cpu_millicores":2000,"memory_bytes":4294967296,"disk_bytes":21474836480},"budget":{"max_record_bytes":2147483648,"max_search_rounds":100,"max_iterations":300,"max_execution_ms":21600000,"sandbox_ttl_ms":21600000,"max_tokens":100000000,"max_cost_usd_micros":null}}
```

执行时限和 TTL 为正整数毫秒，搜索轮次、迭代和 Token 上限允许为零。费用用非负整数微美元，`null` 表示未设置，0 表示没有额度。超出 Web 安全整数范围或非法值返回 422。并发写入旧版本返回 `409 budget_revision_conflict`，请重新读取后再编辑。

未手动设置时，新任务默认允许搜索 100 轮、迭代 300 次，执行时限和沙箱 TTL 各为 6 小时，Token 上限为 1 亿，费用未设上限。已保存的自定义配额优先。创建任务时保存当时的默认值，包括空白任务。后续自动澄清或手工首次建卡均沿用该值，升级前没有快照的空任务保留原默认值。修改默认配额不改变既有任务、冻结版本、外发次数或已发生的消耗。

资源默认值为 2 核、4 GiB 内存、20 GiB 磁盘。CPU 用整数毫核（10 到 1,000,000），内存和磁盘用整数字节（至少 6 MiB 和 1 MiB），上限为 Web 安全整数。旧客户端省略 `resources` 时保留当前三项。磁盘额度与运行记录预算 `max_record_bytes` 分别生效。公开材料的原件、处理结果、清单和配方按工件 ID 去重，仍保留的未选中材料也占用磁盘。取材、暂存上传、方案调整与执行确认共用任务磁盘用量。

## 任务资源审阅

| 请求 | 响应 | 行为 |
| --- | --- | --- |
| `GET /api/resources/capabilities` | `200 Capacity` | 本地 Docker 与 Linux 共同可用的 CPU 和内存容量、当前可用内存、数据盘总量和剩余字节。可写层配额能力为 `layer_quota`。无法探测的项为 null。 |
| `GET /api/tasks/{id}/resources` | `200 TaskResources` | 返回任务修订号 `revision`、当前方案引用 `reviewed`、创建时额度 `initial`、当前额度 `effective` 及已用磁盘 `disk_used_bytes`。 |
| `PATCH /api/tasks/{id}/resources` | `200 TaskResources` | 提交 `command_id`、`expected_revision`、`reviewed` 和完整的 `resources`。返回新修订号和新方案引用。 |
| `GET /api/tasks/{id}/runs/{run_id}` | `200 RunDetail` | `resources` 含冻结的三项额度、采样峰值 `peak_cpu`、`peak_memory`、`peak_disk`、`disk_mode` 和停止原因 `stop`。缺失的历史数据为 null。 |

设置或调整超过已知主机总容量时返回 `422 host_capacity`。只有等待确认的当前方案可以调整。应用后生成新版草稿，保留候选、审阅材料和其他约束，不调用模型。只有发起该次调整的窗口可将已勾选项移到返回的新版引用，确认必须提交新版。修订冲突返回 `409 stale_revision`，仅重验的冻结修复返回 `409 repair_locked`，新磁盘额度不高于已用量返回 `409 disk_in_use`。已排队或执行的版本保持原额度。

新方案在 `environment_spec` 中冻结三项数值。历史方案缺少 `disk_bytes` 时保持原摘要，界面标明历史未记录。旧任务首次编辑时使用原 CPU 和内存，缺失的磁盘以 20 GiB 为起点。复现包的 `run-manifest.json` 记录执行环境，实测有容器时附上 `disk_mode`，既有 v1/v2 包仍可读取。

## 本地沙箱

| 请求 | 响应 | 行为 |
| --- | --- | --- |
| `GET /api/sandboxes` | `200 SandboxDetail[]` | 按创建时间倒序读取本机沙箱，包含任务、Run、配额、采样、状态、时间、保留策略和清理结果。 |
| `POST /api/sandboxes/{id}/stop` | `202 SandboxDetail` | 就绪或活动时提交。发送 `{}` 默认停止后销毁，或显式设置 `retention_policy`。 |
| `POST /api/sandboxes/{id}/release` | `202 SandboxDetail` | 发送 `{}` 请求销毁就绪、活动或已停止的容器。 |

例如向 `POST /api/sandboxes/sb-1/stop` 提交以下请求可在允许时保留已停止的容器至原截止时间。

```json
{"retention_policy":"retain_until_ttl"}
```

202 表示已登记指令。此时 `requested_action` 为 `stop` 或 `release`，`status` 仍是原状态。重新查询列表，等 Supervisor 或资源持有方回写后核对 `STOPPED` 或 `DESTROYED`。从未启动的容器、租约失效和超时清理可能直接销毁。停止与释放不直接修改任务状态或删除已发布报告。最近一次清理的原因和结果见 `cleanup_reason` 和 `cleanup_outcome`，`cleanup=retry` 表示尚待确认。

时间戳统一为 UTC ISO 8601。`started_at` 和 `stopped_at` 分别记录首次进入活动状态和首次确认停止、过期或销毁的时间，旧记录缺失时为 null。`ttl_expires_at` 为到期时间。活动期间约每 3 秒采样 CPU 毫核和内存字节数，`sampled_at` 为最近采样时间。停用、尚未采样或样本超过 15 秒时 `usage` 为 null。缺失的配额或进程用量为 null。

含磁盘额度的沙箱在 `quota`、`usage` 和 `peak` 中按字节给出磁盘上限、任务总占用与采样峰值。容器可写层有强制限额时 `disk_mode=hard`，否则为 `monitor`。两种模式都监控总量。采样间隔内可能短暂超额。达到停止条件时 `resource_stop` 可以是 `TaskDiskLimit`、`TaskMemoryLimit` 或 `DiskMonitorUnavailable`。

不存在返回 404。已过期、已销毁、状态不允许或已有待办指令时返回 `409 sandbox_conflict`，应刷新后核对。非法策略或请求字段返回 422。

## 模型配置和单次探测

### 供应商目录

实例管理接口使用 `/api/settings` 前缀。目录初始值来自原角色设置和宿主环境，首次写入时保留原凭据来源和可匹配的任务授权。保存配置不联网。请求体中的 `expected_revision` 取自 `catalog.revision`，过期返回 409。

| 接口 | 约定 |
| --- | --- |
| `GET /model-catalog` | 返回 `catalog`（版本、供应商、默认值）和 `references`（条目 ID 到活动任务 ID 列表）。密钥仅有标签、来源、版本和 ID。目录响应还包含 `offline`、`credential_store` 和 `credential_issue`，表示 API 的离线状态、凭据库名称及检测到的问题。读取目录不读写已存密钥。 |
| `PUT /providers/{id}` | 创建或整体更新单个 `provider` 及其 `keys`、`models`。只写的 `replacements` 按密钥 ID 提交新增或替换的值。修改端点后需重新提供凭据。 |
| `DELETE /providers/{id}?expected_revision=N` | 删除供应商。默认值或活动任务仍引用的模型可停用，删除返回 409。 |
| `GET /model-defaults`、`PUT /model-defaults` | GET 返回两项模型 ID。PUT 同时写入 `research`、`execution` 和预期版本，返回更新后的目录视图，仅影响新任务与克隆。 |
| `POST /providers/{id}/discover`、`POST /providers/{id}/test` | 提交预期版本和可选的 `role`，测试时还需 `model_id`。每次 POST 直接执行一次，无需 `X-ReproAgent-Consent`。前者通过默认凭据读取兼容服务的 `/models` 并返回去重的 `models`。后者单独测试所选模型，返回诊断结果。 |

供应商的每个模型可选填 `context` 对象。窗口 `context_window_tokens` 默认 128000，有效比例 `effective_context_window_percent` 默认 95。折叠与摘要触发百分比 `micro_compact_trigger_percent` 和 `auto_compact_trigger_percent` 默认 72 和 88，前者须低于后者。可用 `model_auto_compact_token_limit` 覆盖摘要阈值。仅当服务需要回传推理字段时启用 `retain_reasoning_content`，默认关闭。

供应商、模型和密钥使用独立稳定 ID。兼容服务的最小保存请求可以是 `{"expected_revision":1,"provider":{"id":"local","kind":"openai-compatible","name":"本地服务","endpoint":"http://127.0.0.1:9000/v1","models":[{"id":"local-chat","upstream":"chat","alias":"对话"}]}}`。模型的 `key_id` 优先于供应商的 `default_key`，两者均空时无鉴权。凭据失效会阻止调用。供应商的 `kind` 仅接受 `openai-compatible`，端点及各模型的上游 ID 均为必填。读取旧目录时仅返回支持的供应商。失效的默认选择返回 null，旧任务仍保留原绑定，用户需要主动改选模型才能继续。

### 对话模型

- `GET /api/model-options` 获取新任务的可选模型和默认值。`POST /api/tasks` 可带 `"model_selection":{"research":"local-chat"}`，其余角色取默认值。缺少有效配置时返回 409。网页首次发送会把两个角色对应的 `targets[role].fingerprint` 一并放入 `expected_model_fingerprints`，键为 `research` 和 `execution`。提交时若实际目标已改变，返回 409 `model_revision_conflict`，不建单、不外发。
- `GET /api/tasks/{id}/model-selection` 返回 `selected`、`valid`、`revision`、`models`、`history` 和 `offline`。菜单显示每个模型的 `targets[role].destination` 与发送内容。用户主动选中才允许提交。离线任务不能通过改选开启外发。
- `PUT /api/tasks/{id}/model-selection` 使用 `{"role":"research","model_id":"local-chat","expected_selection_revision":1,"command_id":"choose-01"}` 和 `X-ReproAgent-Consent` 头。头部取对应目标的 `scope`。连续改选排队期间应核对原目标的 `fingerprint`。选择版本冲突返回 409，授权范围失效返回 403。成功返回最新选择，同一命令重试不会重复写入。
- 下一轮自动使用新模型。同轮重试与工具调用沿用原选择，凭据撤销和停用仍会拦截外发。改选不触发调用，不改变任务修订、已有审批或累计额度。账单的 `model_info` 记录角色、供应商、请求模型、可得的返回模型、选择版本与估算费率，旧记录可为空。服务提供明细时，`model_info` 另含 `prompt_tokens`、`cached_prompt_tokens`、`completion_tokens` 和 `reasoning_tokens`。缓存和推理属于输入和输出的子项，不重复收费。缺失的分项显示为空。

### 模型错误

凭据解析或保存失败时返回 503。客户端按 `detail.code` 区分原因，展示脱敏的 `detail.message`。保存失败不提交新版本。解析失败不向模型服务发送请求。

| 错误码 | 处理 |
| --- | --- |
| `credential_unavailable`、`credential_bridge_unavailable` | 检查系统安全凭据库或 [WSL 的 Windows 凭据管理器配置](development.md#模型设置联调)。 |
| `credential_store_locked`、`credential_access_denied` | 解锁凭据库或检查运行账户权限。 |
| `credential_write_failed`、`credential_read_failed` | 检查凭据服务及写入限制。 |
| `credential_missing` | 当前账户下没有对应的已存密钥，核对账户或重新录入。 |
| `credential_env_invalid`、`credential_env_mismatch`、`credential_env_missing` | 分别检查环境配置有效性、服务与完整端点一致性、原角色环境密钥。 |

单次探测完成后以 200 的 `result` 表达诊断结果。服务返回 401、403、429 分别为 `auth_failed`、`access_denied`、`rate_limited`。接口 404 为 `endpoint_not_found`，明确报告模型不存在时为 `model_not_found`。超时、证书校验失败、连接失败和无效响应分别为 `timeout`、`tls_failed`、`unreachable` 和 `invalid_response`。上游正文不会返回浏览器。

### 兼容角色接口

目录保存后，旧接口读取对应默认值，写入建立独立的角色配置。对 `/api/settings/models/{role}` 分别操作 `research` 与 `execution`。GET 返回当前生效配置，例如 `{"provider":"openai-compatible","model":"local","endpoint":"http://127.0.0.1:9000/v1","revision":1,"masked_key":null}`。已配置凭据时只返回固定掩码。初始值取自宿主机，离线未配置时为待填写的空表单。

PUT 请求示例为 `{"expected_revision":1,"provider":"openai-compatible","model":"local","endpoint":"http://127.0.0.1:9000/v1","credential":"clear"}`，返回版本递增的配置。供应商目录和角色配置都允许本机及非本机的 HTTP、HTTPS 模型端点，禁止 URL 内凭据、查询串和片段。HTTP 不加密 API Key 与请求内容，请仅在可信网络使用。`keep` 仅保留同角色、提供方及完全相同端点的凭据，`replace` 须额外提交只写字段 `api_key`，`clear` 清除引用且不会再继承环境密钥。`provider` 仅接受 `openai-compatible`。保存不探测。版本过期返回 409 model_revision_conflict，非法输入返回 422 invalid_model_settings，不回显输入，凭据库不可用返回 503 credential_unavailable。

真实模式向同一路径追加 `/test` 并 POST 相同草稿，即向目标模型发送一次固定的 `ping`，可能产生费用。测试不附带任务内容，不保存草稿，无需单独的外发授权头。离线模式返回 403，版本过期返回 409。探测不使用任务额度。200 示例为 `{"result":"connected"}`，未分类的服务故障报告 `provider_error`。其他结果见[模型错误](#模型错误)。

## 导出 OpenAPI 和生成类型

在 `backend/` 中执行以下命令。导出使用 `app.openapi()`，默认写入 `backend/openapi.json`。可传 `--output` 指定其它路径。

```sh
uv sync --locked
uv run --locked python -m reproagent.api.export_openapi
```

从仓库根目录可使用以下命令验证前端类型生成。`TaskEvent` 可通过 `components["schemas"]["TaskEvent"]` 使用，TypeScript 按 `type` 推导对应的 `payload`。OpenAPI 的 SSE 媒体类型通过 `x-event-data-schema` 引用同一 `TaskEvent`。

```sh
npx openapi-typescript@7.13.0 backend/openapi.json -o path/to/generated.ts
```

Part 1 如需生成 `apps/web/openapi.json`，可从 `backend/` 运行 `uv run --locked python -m reproagent.api.export_openapi --output ../apps/web/openapi.json`，再执行前端的类型生成命令。

## 分层验证字段

新方案的 `candidates[].target` 指定文件、变更后的精确依赖、移除的依赖和变量。可写权限仍以 `execution_scope` 为上限。`verification_oracle.rules` 按顺序声明输入、依据、模式（`explicit`、`reference`、`exploratory`）。`acceptance_assertions` 由服务端按顺序生成。`recheck` 非空表示该版本仅复核已保存的修复，仍需正常确认。

报告沿用原有三项验证状态。`fix_verification.assertions` 可带 `layer`（`system` 或 `business`）与 `rule`。`supplements` 记录运行后补充的解析程序和原始观察。`failure_kind` 区分环境、候选偏离、原故障、业务结果不符、验收程序异常和证据不足。`frozen_repair` 是检查失败时保存的工作区与环境引用。新增字段可缺省，旧版本摘要不变。
