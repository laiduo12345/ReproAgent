# 代码协作规范

## 分支与合并

1. 从最新的 `origin/main` 新建分支。使用 `<type>/<short-slug>`，例如 `feat/task-list` 或 `docs/collaboration-workflow`。分支描述使用小写英文字母、数字和连字符。
2. 一个 PR 聚焦一个目标，目标分支为 `main`。按模板填写改动、关联 Issue 和验证结果。有对应 Issue 时，完成该事项用 `Closes #123`，仅关联用 `Refs #123`。
3. 当前 PR 的 `Verify` 检查通过，并获得一名协作者批准后，使用 GitHub 的 **Create a merge commit** 合并。更新分支后，以最新提交的 CI 结果为准。

`Verify` 检查分支名、PR 标题和新增普通提交的首行，安装锁定依赖，构建 Web 并运行前端测试。CI 重新导出 OpenAPI 并生成 TypeScript 类型，两份文件必须与提交内容一致。后端检查覆盖健康检查、任务 API、事件契约、Worker、反馈补研、验证器和存储。模板见 [PR 模板](../.github/PULL_REQUEST_TEMPLATE.md)，本地验证见 [开发指南](development.md)。

面向 `main` 的 PR 修改 MCP、沙箱、沙箱审批、执行 Agent、Worker 服务、网关验收用例、后端依赖声明、锁文件或[验收工作流](../.github/workflows/docker-gateway.yml)时，还会触发 `Docker gateway acceptance`。该工作流在 Ubuntu 上优先从 DaoCloud 准备官方 Python 测试镜像，重试失败后从 Docker Hub 获取同一标签。该回退仅适用于 CI。工作流用真实 Docker 检查执行工具、Run 审计、模型凭据隔离、修复权限、独立验证和复现包回放。测试使用受控模型响应，无需模型账户。真实用例跳过即失败。研究角色权限、任务历史与 SSE 回放用离线测试验证。

修改发行入口、主机启动器、材料镜像构建文件或[发行验收工作流](../.github/workflows/host-distribution.yml)时，`Linux installation and upgrade` 使用一次性测试密钥构建两版完整包，检查本机安装、HTTP 登录、故障回滚、升级及重装。`Windows installer preflight` 编译管理器并测试发行版识别、中文解码和自动重试逻辑。此工作流也可手动运行，不发布构建产物。

## 提交信息与 PR 标题

提交首行和 PR 标题采用 `<type>(<scope>): <summary>`。`scope` 可省略，填写时用小写英文字母、数字和连字符，例如 `api` 或 `web`。摘要用一句中英文写清改动。GitHub 自动生成的合并提交沿用默认格式。

| 类型 | 用途 |
| --- | --- |
| `feat` | 新功能 |
| `fix` | 缺陷修复 |
| `docs` | 文档 |
| `refactor` | 内部重构 |
| `test` | 测试 |
| `build` | 构建或依赖 |
| `ci` | CI 工作流 |
| `chore` | 其他维护 |

示例：`feat(api): 添加任务列表接口`、`fix(web): 修复连接状态显示`、`docs: 补充本地启动说明`。

## Issue

根据目的选择表单，用标题写明具体现象或目标，按表单填写正文。

| 模板 | 标题示例 | 正文要点 |
| --- | --- | --- |
| [缺陷报告](../.github/ISSUE_TEMPLATE/bug.yml) | `[Bug] 工作台刷新后连接状态错误` | 环境、复现步骤、预期与实际结果 |
| [功能建议](../.github/ISSUE_TEMPLATE/feature.yml) | `[Feature] 支持筛选任务列表` | 使用场景、期望行为和验收条件 |
| [开发任务](../.github/ISSUE_TEMPLATE/task.yml) | `[Task] 更新启动命令` | 目标、范围和完成标准 |
