# API 契约

## `GET /api/health`

用于确认 API 进程可达。成功时返回 HTTP 200，响应体为 `{"status":"ok"}`。Web 工作台据此显示连接状态。

API 启动后可在 FastAPI 的交互式文档中查看接口结构并发起请求。[开发指南](development.md) · [FastAPI 接口文档](http://127.0.0.1:8010/docs)

## M0 任务生命周期契约草案

以下路由供 Web 生成类型和编写 MSW 桩。FastAPI 草案对通过参数与请求体验证的请求返回 HTTP 501。表中的成功响应是联调目标，真实 REST、下载和基础 SSE 由 [#14](https://github.com/laiduo12345/ReproAgent/issues/14) 接入，历史分页和游标补拉按 [M2 工作项](todos/part2-orchestration.md) 落地。

| 方法与路径 | 成功响应 | 用途 |
| --- | --- | --- |
| `GET /api/dashboard/summary` | `200 DashboardSummary` | 获取待确认、执行中、排队及沙箱占用统计。 |
| `GET /api/tasks` | `200 TaskSummary[]` | 按可选的 `search` 和 `status` 查询列表。`search` 匹配任务编号或展示名。 |
| `POST /api/tasks` | `201 TaskDetail` | 创建任务。JSON 请求体可带首次描述 `prompt`，也可提交 `{}` 创建空白任务。 |
| `GET /api/tasks/{id}` | `200 TaskDetail` | 获取任务状态、修订号、已确认版本和最新运行编号。 |
| `GET /api/tasks/{id}/messages` | `200 TaskMessage[]` | 读取当前对话消息。 |
| `POST /api/tasks/{id}/messages` | `201 TaskMessage` | 提交纯文本消息，JSON 请求体包含 `text`。 |
| `GET /api/tasks/{id}/goal` | `200 GoalCardVersion` | 读取最新的目标卡片快照。 |
| `POST /api/tasks/{id}/goal/confirm` | `200 ConfirmationResponse` | 提交已审阅的目标版本。 |
| `GET /api/tasks/{id}/plan` | `200 PlanDraft` | 读取最新方案草案、候选方案、判据和执行边界。 |
| `POST /api/tasks/{id}/plan/confirm` | `200 ConfirmationResponse` | 提交已审阅的草案版本和已选候选项。 |
| `GET /api/tasks/{id}/progress` | `200 RunProgress` 或 JSON `null` | 获取最近运行的状态与当前阶段。任务尚无运行时返回 `null`。 |
| `GET /api/tasks/{id}/runs/{run_id}/report` | `200 ReportResponse` | 读取结构化验证结果和已发布的报告、工件、复现包引用。 |
| `GET /api/tasks/{id}/artifacts/{artifact_id}` | `200 application/octet-stream` | 按任务和工件编号下载文件。 |
| `GET /api/tasks/{id}/runs/{run_id}/reproduction-package` | `200 application/zip` | 下载指定运行的复现包。 |
| `GET /api/tasks/{id}/events` | `200 EventPage` | 分页读取历史事件。 |
| `GET /api/tasks/{id}/events/stream` | `200 text/event-stream` | 订阅实时事件或按游标续传。 |

`TaskSummary.id` 对应领域的 `task_id`。草案以目标摘要提供 `title`，缺少摘要时使用任务编号。`WAITING_USER` 需要 `waiting_reason`，其它任务状态可省略该字段或返回 `null`。Dashboard 按任务去重，`waiting_confirmation` 统计等待确认目标或方案的任务，`executing` 统计有 `PROVISIONING` 或 `RUNNING` 运行的任务，`queued` 统计有排队作业的任务。`sandbox_usage` 以 `used` 和 `capacity` 表示正在占用的名额和总容量。

### 确认和错误响应

两阶段确认均提交 `reviewed`（含 `object_id`、`version`、`content_hash`）和读取任务时取得的 `expected_revision`。目标确认的 `object_id` 来自目标卡片的 `goal_id`，方案确认的 `reviewed` 对应 `PlanDraft.reference`，还需提交非空的 `selected_candidate_ids`。后端根据已审阅内容校验并固化正式方案包，返回任务详情和绑定正式版本的 `Confirmation`。按钮与明确的对话确认遵守同一版本校验，确认渠道由服务端记录。

任务或所需资源不存在时，返回 HTTP 404 和 `detail.code = "not_found"`。例如，在报告发布前读取报告。确认的版本、摘要或修订号已变化时返回 HTTP 409 和 `stale_confirmation`，前端重新读取详情并请用户审阅。当前状态或选择无法完成确认时返回 HTTP 409 和 `confirmation_conflict`。业务错误采用 `{"detail":{"code":"…","message":"…"}}`。字段验证失败保留 FastAPI HTTP 422 的 `detail` 数组。

下载响应通过 `Content-Disposition` 提供文件名。下载路径使用 API 返回的资源编号，报告响应和 SSE 信封中的引用均可用于定位相应资源。

### 历史分页和 SSE

历史查询的 `limit` 为 1 到 100，默认 50。首页可省略 `cursor`，按 `seq` 升序返回。后续请求原样传回 `next_cursor`，该字段为 `null` 时已到末页。`cursor` 是任务内的不透明字符串。

历史 `items` 与 SSE 的 `data` 使用同一 `TaskEvent` 联合类型。信封字段为 `event_id`、`seq`、`task_id`、可选的 `run_id`、`type`、`timestamp` 和 `payload`。时间使用带时区的 ISO 8601 字符串，服务端统一为 UTC。任务级事件可省略 `run_id` 或返回 `null`，运行级事件必须提供 `run_id`。

| `type` | `payload` | 客户端行为 |
| --- | --- | --- |
| `task.status_changed` | `status`、`waiting_reason`（可选）、`revision` | 同步任务状态和修订号。 |
| `message.added` | `message_id` | 读取当前对话消息。 |
| `goal.updated` | `version`（`VersionRef`） | 刷新目标卡片详情。 |
| `plan.updated` | `version`（`VersionRef`） | 刷新方案草案详情。 |
| `execution.stage_changed` | `stage`、`status`（`RunStatus`） | 更新该运行的执行阶段。 |
| `log` | `message`、`channel`（可选） | 追加该运行的日志片段。 |
| `report.ready` | `report`（`ArtifactRef`） | 使用信封的 `run_id` 读取报告。 |

```text
id: evt-101
data: {"event_id":"evt-101","seq":101,"task_id":"task-1","type":"plan.updated","timestamp":"2026-12-08T06:12:00Z","payload":{"version":{"object_id":"plan-1","version":4,"content_hash":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"}}}

```

SSE 的 `id` 等于 `event_id`，客户端可通过标准 `message` 事件接收 JSON。自动重连时优先采用 `Last-Event-ID`，也可用 `after_seq` 请求同一任务内 `seq` 严格大于给定值的事件。游标无法在该任务下解析时返回 HTTP 400 和 `invalid_cursor`。历史分页与 SSE 可覆盖同一事件，客户端合并后按 `seq` 排序，按 `event_id` 去重。`seq` 在单个任务内可能跳号。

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
