# M2 联合验收中的 Part 2 预算与审批

本记录对应 [#62 的预算与审批演练](https://github.com/laiduo12345/ReproAgent/issues/62)。两组演练均基于 `b8ccaf4`，使用临时 SQLite 数据库。

## 四维预算与人工决议

在 WSL 2 的 Ubuntu 26.04 上，通过 HTTP 接口创建任务并确认目标或资料包。Worker 使用应用的计量、账本和状态转换，模型、检索及执行内容使用固定样例。每行分别提交追加和拒绝，各使用新任务。批准追加后，新 Worker 从头执行同一阶段的样例。

| 限额 | 初始上限 | WSL 耗尽时已结算 | 追加后 | 拒绝后 |
| --- | --- | --- | --- | --- |
| 搜索轮次 | 1 | 1 轮 | 累计 3 轮，等待确认资料包 | 任务失败，作业不再启动 |
| 迭代次数 | 1 | 1 轮 | 累计 3 轮，新 Run 完成 | 任务失败，无新 Run |
| 执行时限 | 80 毫秒 | 80 毫秒 | 上限提高到 120 秒，新 Run 完成 | 任务失败，无新 Run |
| Token | 10 | 6 Token | 累计 18 Token，等待确认资料包 | 任务失败，作业不再启动 |
| 费用 | 10 微美元 | 6 微美元 | 累计 18 微美元，等待确认资料包 | 任务失败，作业不再启动 |

10 个场景均进入 `WAITING_USER(budget_exhausted)`，待批记录标明触发维度。重建 API 应用和 Worker 实例后，仍可从同一 SQLite 回读任务、事件、审批和账单。相同命令重试返回同一决议，事件不重复。执行恢复沿用已冻结的目标和资料包，保留原 Run 的失败记录与账单，新尝试使用新的 Run 编号。

模型按每 Token 1 微美元估算。首次调用结算 6，余额 4，第二次请求预留 6 时被拦截。总上限提高到 20 后，重跑两次调用均成功。检索同样核对挂起前只调用一次，恢复后调用两次。执行时限用例让工作流等待 2 秒，在 Worker 返回后检查首次等待已被取消，追加后能完成等待并继续执行。

## 容器停止与保留

在 WSL 2 的 Ubuntu 24.04 和 Docker Engine 29.1.3 上复跑 [#119](https://github.com/laiduo12345/ReproAgent/pull/119) 的两个真实 Docker 用例，分别通过 HTTP 提交默认取消和停止后保留。默认取消后实际容器销毁。保留分支先确认容器停止，TTL 到期后销毁，并按顺序留下取消保留、到期销毁的审计记录。两组合计完成 315 次 HTTP 写入和 105 次事件读取，SQLite WAL 完整性检查通过。

WSL 的预算矩阵和两个 Docker 用例均通过。Windows 的预算、审批、任务控制及 Worker 回归共 46 项通过。

## 复跑

在 `backend/` 运行以下命令。Docker 用例需要可用的 Linux Docker Engine 和已缓存的 `docker.io/library/python:3.12-slim-bookworm` 镜像。

```bash
PYTHONPATH=tests uv run --locked python -m unittest -v test_approval_api.BudgetApprovalDrill
REPROAGENT_DOCKER_TESTS=1 PYTHONPATH=tests uv run --locked python -m unittest -v \
  test_supervisor.SupervisorDockerTests.test_default_cancellation_confirms_absence \
  test_supervisor.SupervisorDockerTests.test_retained_cancellation_stops_container_until_ttl
```

## Part 3 复验

在 a5f58cf 上复验多轮上下文下沉、五组额度的追加与拒绝、首次澄清、研究、执行、用户补研和阻塞回流。模型计量测试通过真实适配器解析固定 Chat Completions 响应，核对账单使用响应报告的 token、各操作只结算一次、执行计量绑定对应 Run，且耗时覆盖模型调用。计量使用高分辨率单调时钟，避免 Windows 把短请求记为 0 毫秒。真实供应商属于独立联测。

### #56 候选沙箱与审批

旧版模型后端的[三组审批实验](https://github.com/laiduo12345/ReproAgent/blob/a42137cfe92a4bfe0c0d8cabf6aa1258659a4c19/docs/m2-e2e/part2-budget-approval.md#L42)只适用于当时的验收版本。当前的执行路径见[自主修复验收](../development.md#自主修复验收)。

- 通过生产 Worker 装配模拟两轮检查失败、第三轮成功。历史与最近输出合计等于 8,192 字节时保留，超出后归档历史。核对目标、断言、可写范围、最近失败及下载工件的 SHA-256。
- 分别复跑检索、迭代、执行时限、Token 和费用的追加与拒绝。首次研究、用户补研、阻塞回流和执行分别核对账单与操作编号。人工等待不计入模型用时，仍受执行时限约束。
- 普通越界补丁进入换版，直接允许返回 409，换版后等待重新确认资料包。夹带受保护目标时整单拒绝。并发领取同一许可只成功一次。暂停、取消、失去租约及拒绝后迟到的操作均不能消费旧许可。已领取但结果不明的作业进入 `recovery_uncertain`。

在 `backend/` 复跑以下测试。

```bash
PYTHONPATH=tests uv run --locked python -m unittest -v \
  test_agent_adapters test_execution_agent test_real_runtime test_approval_api \
  test_worker test_feedback_research test_budget_ledger test_attempt_artifacts \
  test_research_agent test_task_controls test_mcp_tools
```

前端断线交互与真实供应商的计费核对留给 [#62 四方联合演练](https://github.com/laiduo12345/ReproAgent/issues/62)。
