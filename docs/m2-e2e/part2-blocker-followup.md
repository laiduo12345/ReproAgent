# M2 联合验收中的 Part 2 执行受阻补研

对应 [#62 的 UC-03](https://github.com/laiduo12345/ReproAgent/issues/62) 和 [#49](https://github.com/laiduo12345/ReproAgent/issues/49)。以 `87bc96a` 为基线，以固定候选执行结果和检索材料走真实任务 API、Worker、研究代理、计量适配器和 SQLite。原报告来自实际走完编排的 Run。执行器和外部供应商响应使用固定样例。

| 检查项 | 结果 |
| --- | --- |
| 候选执行受阻 | 失败尝试及证据持久化，原 Run 已结束。补研一直关联同一 Run、尝试和阻塞类型。检索及模型输入未带出原始执行诊断或工件标识。 |
| 预算不足和续批 | 可用搜索轮次为 0 时，任务进入 `WAITING_USER(budget_exhausted)`，无检索或模型调用，原账单和外发授权保持一致。以请求编号通过 API 追加 1 轮，重放同一决议返回原记录。一轮补研后结算 1 个搜索轮次、17 样例 Token、17 微美元，外发请求额度扣 3 次。 |
| 新候选与原报告 | 新稿可回读来源，沿用冻结目标、执行范围和判据。重新确认前原报告可查且只有原 Run。旧稿确认返回 409，新稿明确确认后才生成第二个 Run。 |
| 授权范围变化 | 同批复验覆盖 `plan_change`。直接批准返回 409，`request_revision` 发布待确认新版，作废旧稿确认和正在处理的旧作业。确认新版后才生成采用新范围的资料包，原包保留。 |

在 `backend/` 复跑以下用例。

```bash
PYTHONPATH=tests uv run --locked python -m unittest -v \
  test_worker.WorkerTests.test_blocker_followup_waits_for_budget_then_resumes_same_handoff \
  test_worker.WorkerTests.test_blocked_run_keeps_report_and_frozen_oracle_while_research_reopens_review \
  test_research_review.ResearchReviewTests.test_execution_scope_revision_requires_explicit_review_of_the_published_plan
```

## Part 3 复验

基于 main 的 a5f58cf 重新跑通 #55 的三个路径。

| 路径 | 离线验收 |
| --- | --- |
| 检索与证据 | GitHub、Stack Exchange 和 pandas 官方文档的固定材料覆盖单源降级、为同一修复合并三条原始引用、保留适用前提不同的候选。合并后可同时追溯原始引用和 Agent 推导。无证据时保留解释和追问。 |
| 双模式 | 自动研究保留多个独立候选。指定模式保留冻结目标中的核心方法，受阻时追问，变更范围进入新版确认。工作台读取目标的研究模式。 |
| 执行阻塞 | API、SQLite、Worker 与 ResearchAgent 通过冻结的 Run、尝试和证据交接联测。额度不足时外部调用为零，批准增加一轮后使用同一阻塞记录完成补研，原报告、判据和范围保持可读。确认新版后才创建新 Run。 |

在 backend/ 复跑 test_research_agent、test_feedback_research、test_worker 和 test_research_review。真实供应商和四方端到端联验归 [#62](https://github.com/laiduo12345/ReproAgent/issues/62)，Codex 工具审批由 [#56](https://github.com/laiduo12345/ReproAgent/issues/56) 跟踪。
