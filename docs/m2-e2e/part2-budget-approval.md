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

前端断线交互、真实 Codex 审批及真实模型用量的验收继续由 [#62](https://github.com/laiduo12345/ReproAgent/issues/62) 跟踪。M2 关口按四方联合结果收口。

## Part 3 复验

在 a5f58cf 上复验多轮上下文下沉、五组额度的追加与拒绝、首次澄清、研究、执行、用户补研和阻塞回流。模型计量测试通过真实适配器解析固定 Chat Completions 响应，核对账单使用响应报告的 token、各操作只结算一次、执行计量绑定对应 Run，且耗时覆盖模型调用。计量使用高分辨率单调时钟，避免 Windows 把短请求记为 0 毫秒。真实供应商及 Codex 原生 RPC 属于独立联测。

当前 Worker 在宿主启动 Codex App Server，运行时未绑定审批回调。宿主机进程的命令与写文件授权需要继续对接沙箱执行边界，原生审批允许、拒绝与重启续接仍待验收。现有测试覆盖预算审批和方案变更审批。
