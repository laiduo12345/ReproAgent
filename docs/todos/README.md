# 分阶段 TODO 与 GitHub Issue 批量同步指南

本目录存放 ReproAgent 四部分的阶段 TODO 和 GitHub Issue 批量同步说明。任务对齐[架构分工与模块契约](../work-division-and-contracts.md)及[代码协作规范](../contributing.md)。

## 1. 四部分 TODO 清单

- [Part 1 TODO：交互工作台与多端接入](part1-frontend.md)
- [Part 2 TODO：领域核心、任务编排与控制平面](part2-orchestration.md)
- [Part 3 TODO：Agent 运行时、上下文与 MCP 工具网关](part3-agent-mcp.md)
- [Part 4 TODO：沙箱运行时、独立验证、资源守护与评测](part4-sandbox-verifier.md)

## 2. Issue 清单结构（共 36 条）

本地清单 `docs/todos/issues-manifest.json` 按阶段组织。已发布的任务可在 GitHub 查看。[ReproAgent Issues](https://github.com/laiduo12345/ReproAgent/issues)

| 阶段 Milestone | 数量 | 构成说明 |
| --- | --- | --- |
| `M0: 契约冻结与脚手架` | 10 条 | 9 条可执行叶单（`M0-P2-1~3`、`M0-P1-1~2`、`M0-P3-1~2`、`M0-P4-1~2`）+ 1 条四方契约评审关口 `M0-GATE` |
| `M1: 单案端到端闭环` | 16 条 | 15 条可执行叶单（Part 1×5、Part 2×4、Part 3×3、Part 4×3）+ 1 条 `pandas CSV` 闭环验收关口 `M1-GATE` |
| `M2: 安全加固与韧性恢复` | 5 条 | 4 条模块追踪父单（`M2-P1~P4`）+ 1 条安全对抗与恢复演练关口 `M2-GATE`（待 M1 复盘后展开子单） |
| `M3: 多端接入与验收交付` | 5 条 | 4 条模块追踪父单（`M3-P1~P4`）+ 1 条最终验收关口 `M3-GATE`（待 M2 复盘后展开子单） |

同步脚本同时自动创建 **4 个 Milestone** 与 **10 个正交 Label**（`part:1-frontend` ~ `part:4-sandbox-verifier`、`cross-module`、`contract`、`gate`、`blocked`、`priority:p0`、`priority:p1`）。

## 3. 使用 `gh` CLI 一键同步

同步需要本地脚本 `scripts/sync_github_issues.py` 和清单 `docs/todos/issues-manifest.json`，这两个文件由 Git 忽略。运行前安装 Python 3.12+ 和 GitHub CLI，并通过 `gh auth login` 登录有目标仓库写权限的账号。[GitHub CLI](https://cli.github.com/)

在仓库根目录执行：

```sh
# 1. 先做校验与演练（不访问 GitHub，校验依赖无环、字段完整与 CI 分支/PR 命名规范）
python scripts/sync_github_issues.py --dry-run

# 2. 推荐分波导入：先同步 M0 + M1（或仅同步 M0）
python scripts/sync_github_issues.py --milestones M0 M1

# 3. 同步全部 M0–M3（含 M2/M3 追踪父单）
python scripts/sync_github_issues.py

# 4. 修改清单后如需同步更新已建 Issue 的正文/标签/里程碑
python scripts/sync_github_issues.py --update-existing
```

脚本特性说明：
- **幂等防重**：每条 Issue 正文内置 `<!-- reproagent-issue-key: KEY -->` 标记，重复运行不会产生重复单。
- **两阶段自动互链**：Pass 1 创建缺失 Issue 后，Pass 2 自动把 `depends_on`、`unblocks` 与关口清单解析为可点击的真实 `#编号`。
- **指定目标仓库**：默认自动读取 `git remote origin`，也可通过 `--repo OWNER/REPO` 显式指定。
