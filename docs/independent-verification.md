# M1 基线复现与独立验证

`IndependentVerifier` 实现既有的 `VerificationRunner` 端口。`BaselineRunner` 负责复现原始故障、保留命令证据并冻结工作区快照。`OracleFreezer` 核对已确认方案、Oracle 摘要和实际文件。Worker 仍按现有流程逐个克隆候选；验证器从已完成候选的工作区创建新快照，再克隆到全新断网容器中。候选容器由 Worker 管理，基线和验证容器由各自的执行方清理。

## 输入与判定

- `IssuePackageVersion.reproduction_steps` 中每项是一条已确认的命令，以 POSIX 引号拆成 argv，默认不经过 shell。首个非零退出的命令必须在 stdout 或 stderr 包含 `observed_behavior` 的字面错误特征。已确认方案应提供可直接匹配的原始错误片段。
- Oracle 文件由方案确认时冻结。如果只有一个 Python 文件，直接使用它作为测试入口；包含多个文件时，在冻结文件列表中加入 `verification.json`，指定 Python 入口与启动前复制到基线工作区的输入。所有路径相对包根目录。示例：

```json
{"schema_version": 1, "script": "checks.py", "inputs": ["sample.csv", "reproduce.py"]}
```

- Oracle 在 `/oracle/` 以只读方式挂载，工作目录为 `/workspace/`。验证器在每次测试前后核对挂载的只读属性与文件 SHA-256。入口接收 `baseline` 或 `fix` 参数。Oracle 应作为独立评测程序，候选程序的输出仅用于计算断言，不能直接用作 Oracle 的报告。输出一个 JSON 对象：

```json
{"assertions": [{"id": "id_dtype", "passed": true, "expected": "Int64", "observed": "Int64"}]}
```

- `baseline` 必须报告全部 `failure_assertions`，每条通过表示原始故障现象存在。`fix` 必须报告全部 `acceptance_assertions` 与 `regression_assertions`。每阶段报告中的 ID 与批准列表精确匹配，所有通过退出 0，否则退出 1。报告不完整、超时、摘要变化或退出码和报告矛盾时，返回 `INCONCLUSIVE`。
- 原始故障未命中返回 `NOT_REPRODUCED`，提前结束。主机或容器环境拒绝准备返回 `ENVIRONMENT_UNSUPPORTED`。故障复现后，目标或回归断言失败返回 `REPRODUCED_UNRESOLVED`，全部通过才返回 `VERIFIED_CONDITIONAL`。结果列出环境准备、基线复现、修复验证三阶段、适用条件及未验证边界。基线触发和 Oracle 输出以 JSON 工件发布。

本阶段支持通过已审阅的 Python Oracle 验证固定实验。生产联调时需要让 ResearchAgent 生成上述双阶段入口与可匹配的错误特征，并由 Worker 注入真实适配器。Oracle 只读挂载可保护测试文件；更广的对抗验收见 M2 计划。

## 命令

从仓库根目录运行离线契约测试：

```sh
cd backend
uv run --locked python -m unittest discover -s tests -p test_verification.py -v
```

真实 Docker 验收需要 Linux/WSL 2 和本地 Docker Engine，环境要求见 [Docker 沙箱运行时](development.md#docker-沙箱运行时)。提前从黄金案例的 `uv.lock` 准备匹配目标架构与 Python 3.11 的全部 wheel，校验锁文件中的下载摘要，放入专用目录。验收入口使用这些 wheel 离线安装 pandas 及其依赖。从仓库根目录运行：

```sh
uv run --locked --project backend python tests/e2e_cases/case_pandas_csv_dtype/verify_with_docker.py \
  --wheelhouse /absolute/path/to/wheels
```

预期先输出 `NOT_REPRODUCED` 并跳过修复，随后对原始黄金案例跑出 `VERIFIED_CONDITIONAL: 3/3`。报告、SQLite 工件索引和原始证据保存在 `var/issue25-verification/` 下的独立运行目录。
