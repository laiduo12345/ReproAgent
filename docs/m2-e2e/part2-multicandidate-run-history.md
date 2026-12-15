# M2 联合验收中的 Part 2 多候选、重跑与克隆

本记录对应 [#62 的多候选与重跑验收](https://github.com/laiduo12345/ReproAgent/issues/62)，基于 `87bc96a`。任务从 API 新建并确认，Worker 使用离线固定样例执行两个候选并给出可预期的裁决。报告、ZIP、SQLite 工件存储与历史 API 使用正式实现。

## 结果

| 检查项 | 对账结果 |
| --- | --- |
| 候选归属 | 每个 Run 的两个候选共用同一冻结基线，各自从原始内容克隆。一项验证通过，一项未通过。报告及历史详情按各自的 Attempt 编号关联补丁、日志和验证证据。 |
| 归档归属 | 原运行和重跑各生成一份报告与 ZIP。四个 Attempt 的 12 份独立工件分别比对下载内容、大小、SHA-256 和 ZIP 项。各 Run 的 ZIP 只含各自的候选工件及共用的冻结输入和判据。ZIP 的 `changes.patch` 来自通过验证的候选，`report.json` 与该 Run 的报告字节一致。 |
| 重跑与回读 | 重跑创建新 Run，保留来源 Run 编号及冻结资料包。同一命令重试仍返回上述新 Run。原 Run 的详情、账单、报告和 ZIP 均保留，重建 API 应用后可按原编号查询。 |
| 克隆与过期 | 从原报告克隆会复制该次 Run 冻结的输入并生成新工件编号，任务进入等待目标确认。新任务的运行和账单为空，读取源任务的报告、ZIP 和候选补丁返回 404。原补丁过期时，历史详情标注 `missing`，原报告与 ZIP 仍可下载。冻结输入过期后发起新克隆，回执列出需重新上传的文件。 |

## 复跑

在 `backend/` 执行以下命令。

```bash
PYTHONPATH=tests uv run --locked python -m unittest -v test_attempt_artifacts.CandidateHistoryDrill
```

本轮核对 API 和归档归属。真实模型与 Docker 的多候选执行、浏览器下载和 ZIP 重演继续由 [#62 联合验收](https://github.com/laiduo12345/ReproAgent/issues/62)跟踪。
