# M2 联合验收中的 Part 2 目标换版

本记录对应 [#62 的目标改变验收](https://github.com/laiduo12345/ReproAgent/issues/62)，基于 `87bc96a`。使用任务 API、临时 SQLite 和固定离线 Worker，走完已有冻结资料包和已归档 Run 的目标换版流程。

## 结果

| 场景 | 结果 |
| --- | --- |
| 冻结目标发起换版 | 原 Run 的执行结果先归档。受阻补研发布待审草稿后，用户追加“缺失的整数值在导出后仍为空”作为验收条件。目标进入待确认，重复提交同一命令返回原回执。 |
| 旧确认重放 | 使用最新任务修订提交旧目标或旧方案引用均返回 409。新版目标完成确认和研究后，Worker 等待新版方案确认。此时仍只有原 Run，队列中没有可领取的执行作业。 |
| 再次授权执行 | 用户明确确认新版方案后，创建一个新 Run。Worker 按新版资料包读取新判据及 `nullable.csv` 的写入范围。原资料包仍只记录 `integers.csv` 的写入范围。 |
| 冻结记录回读 | 两版已确认目标及资料包分别关联原 Run 和新 Run。原 Run 的账单、报告和 ZIP 逐项保持一致，重建 API 应用后也能读取原 Run。新版执行完成后，使用旧资料包重跑仍返回 409。 |

## 复跑

在 `backend/` 执行以下命令。

```bash
PYTHONPATH=tests uv run --locked python -m unittest -v \
  test_research_review.ResearchReviewTests.test_goal_revision_after_archived_run_requires_fresh_execution_approval
```

工作台的换版交互、真实 Agent 补研和实际授权联调继续由 [#62](https://github.com/laiduo12345/ReproAgent/issues/62) 跟踪。
