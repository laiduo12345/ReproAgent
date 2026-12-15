# M2 联合验收中的 Part 2 同目标补研

本记录对应 [#62 的 UC-02](https://github.com/laiduo12345/ReproAgent/issues/62)。以 `87bc96a` 为基线，用固定检索材料和模型响应，经实际 `ResearchAgent`、Worker、计量适配器、SQLite 与任务 API 验证重审流程。

| 检查项 | 结果 |
| --- | --- |
| 冻结目标与作业 | 在同一冻结目标下提交“保留第一项，再找兼容 pandas 1.5 的方案”。重试返回同一回执，确认新版前运行列表为空。 |
| 检索与回读 | 首轮材料不足，第二轮使用细化检索词。API 可回读两轮进度、公开来源及新增 1 项、保留 1 项、排除 1 项的摘要。轮次与摘要只发布格式校验通过的数字。 |
| 预算与范围 | 账单增加 2 个搜索轮次和 28 个样例 Token，记录 4 笔结算。原外发范围保留，测试额度扣 6 次请求。重试同一补研命令后账单保持一致。 |
| 新版确认 | 旧草稿仍可只读回看，确认旧稿返回 409。新版沿用原目标、执行范围和判据。正式确认只提交新选择，冻结资料包只记录明确勾选的方案。 |

在 `backend/` 复跑以下用例。

```bash
PYTHONPATH=tests uv run --locked python -m unittest -v \
  test_feedback_research.SameGoalFeedbackDrill
```

真实检索及工作台刷新、重审继续由 [#79](https://github.com/laiduo12345/ReproAgent/issues/79)、[#80](https://github.com/laiduo12345/ReproAgent/issues/80) 和 [#62](https://github.com/laiduo12345/ReproAgent/issues/62) 联验。
