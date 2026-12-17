# M3 三类黄金案例研究复验

对应 [#153](https://github.com/laiduo12345/ReproAgent/issues/153)。以 5681714 的三个冻结夹具为输入，保留原判据与允许修改的文件。运行前后的真实检索均使用同一批公开检索服务，模型使用已登录的 Codex CLI 0.178.0-alpha.5。

| 案例 | 原查询命中 | 定向查询命中 | 官方资料 | 实际 Codex 研究 |
| --- | --- | --- | --- | --- |
| pandas CSV | 3/5 | 3/5 | 2/2 | 1 个研究回合，3 个候选，1 份判据草案，23,800 token |
| NumPy/OpenCV | 4/5 | 5/5 | 1/1 | 1 个研究回合，1 个候选，1 份判据草案，22,274 token |
| GBK | 0/0 | 3/3 | 1/1 | 1 个研究回合，2 个候选，1 份判据草案，21,043 token |

每个案例每种查询取 1 次样本，分母为返回并保留的社区结果数，最多 5 条。pandas 以 read_csv 和 dtype 或 Int64 为命中。GBK 以编码名与解码词同时出现为命中。NumPy/OpenCV 以两个库名和导入错误或 ABI 关键词同时出现为命中。这是相关性代理指标，定向查询本身也使用这些主题条件过滤社区结果。0/0 表示没有结果。查询顺序、社区索引和来源可用性可能影响数字。

GBK 原查询为“修复 CSV GBK 解码错误并保留中文”，NumPy/OpenCV 原查询为“NumPy OpenCV cv2 ImportError multiarray”。pandas 沿用原定向词。改动后 GBK 和 NumPy/OpenCV 优先取官方说明，社区搜索仅使用固定公开词。以单源故障、无关帖子及官方资料可用的固定输入复验降级。假修复、冻结文件篡改和限定补丁范围由黄金夹具回归验证。

真实研究从已构造的确认目标开始，三个案例均未运行澄清回合。判据草案通过生成阶段的检查。容器内可执行率、真实补丁收敛步数和最终裁决仍待 Docker 重演和 #155 对齐。本机 WSL 没有 Docker CLI。真实记录仅保留聚合数值。

在 backend 目录运行以下离线复验。

```bash
uv run --locked python -m unittest discover -s tests -p test_research_agent.py
uv run --locked python -m unittest discover -s tests -p test_feedback_research.py
uv run --locked python -m unittest discover -s tests -p test_worker.py
uv run --locked python -m unittest discover -s ../tests/e2e_cases -p test_golden.py
```
