# pandas CSV Int64 黄金案例（Issue #10 / M0-P4-2）

本夹具位于 `tests/e2e_cases/case_pandas_csv_dtype/`，对应 [Issue #10](https://github.com/laiduo12345/ReproAgent/issues/10)，供四部分统一使用。环境和三项断言对齐 Assignment 2 的 [UI-02 目标卡片](reference/assignment2/图片和附件/UI-02-chat.png)、[UI-03 方案确认](reference/assignment2/图片和附件/UI-03-research.png)与 [UI-05 验证报告](reference/assignment2/图片和附件/UI-05-report.png)。

## 问题与固定输入

`sample.csv` 有 7 行数据，包含普通正整数、零、负整数、`2147483647` 和两处空 ID。原始代码直接调用 `pd.read_csv(path)`，含缺失值的 `id` 列被推断为 `float64`，空值表现为 NaN。业务要求可空整数 `Int64`，因此原始脚本输出实际类型后抛出：

```text
id.dtype = float64
AssertionError: Expected id.dtype == Int64, got float64
```

这是业务类型要求触发的断言失败，`float64` 推断本身是 pandas 的正常行为。参考修复在读取时增加 `dtype={"id": "Int64"}`，保留缺失值及非空整数。依据为 pandas 2.2.3 的 [可空整数说明](https://pandas.pydata.org/pandas-docs/version/2.2.3/user_guide/integer_na.html)与 [read_csv dtype 参数](https://pandas.pydata.org/pandas-docs/version/2.2.3/reference/api/pandas.read_csv.html)。

## 交付文件

| 文件 | 职责 |
| --- | --- |
| `sample.csv` | 固定输入，缺失 ID 的零基行位置为 `[1, 6]` |
| `reproduce.py` | 原始 `load_csv(path)` 函数与可独立执行的业务失败入口 |
| `case.json` | 本夹具的环境、触发命令、错误特征、断言 ID、预期结果及允许修补范围 |
| `oracle.py` | 与待修代码分离的三项断言，提供 JSON 输出和非零失败退出码 |
| `oracle-manifest.json` | 冻结 `case.json`、`oracle.py` 和 `sample.csv` 的 SHA-256 与 bundle hash |
| `reference.patch` | 只修改 `reproduce.py` 中一行 CSV 读取代码的参考补丁 |
| `pyproject.toml`、`uv.lock` | 独立的 Python 3.11 实验环境及包含包哈希的依赖锁文件 |
| `run_case.py` | 复现原始失败三次，在临时副本应用补丁，再用同一冻结 Oracle 验证 |
| `test_fixture.py` | Oracle 的回归测试，覆盖数据被改动、丢行、填零和冻结资产漂移 |
| `.gitattributes` | 强制夹具文本使用 LF，保证 Windows/Linux 检出的字节哈希一致 |

`case.json` 是测试夹具元数据，不代替 Part 2 维护的 `IssuePackageVersion` / `VerificationOracle` 领域契约。该案例不依赖 Issue #9 的沙箱实现，不修改后端 Python 3.12+ 的依赖。

## 冻结的三项断言

| ID | 验收要求与检查方式 | 原始代码 | 参考补丁后 |
| --- | --- | --- | --- |
| `id_dtype` | 类型严格等于 `pd.Int64Dtype()`，区分 `Int64`、`int64` 和 `float64` | 失败：`float64` | 通过：`Int64` |
| `missing_values` | 行数、缺失位置不变，缺失标量必须是 `pd.NA` | 失败：NaN | 通过：`<NA>` |
| `non_null_integers` | 非空整数值及顺序不变，同时检查行数、列结构和 `name` 列，防止删行或错位 | 通过 | 通过 |

Oracle 使用标准库 `csv` 解析期望整数和缺失位置，不复用待修的 pandas 类型推断。非空整数期望为 `[101, 102, 0, -7, 2147483647]`。本输入中的数值均可被 float64 精确表示，以便原始基线与界面原型一致地呈现“类型和缺失值失败、已有整数值不变”。

每个文件先按原始字节计算 SHA-256；`bundle_hash` 是 manifest 中 `files` 数组经 `json.dumps(files, sort_keys=True, separators=(",", ":"))` 序列化为 UTF-8 后的 SHA-256。正常重演只校验，不重新生成哈希。调整冻结资产时须明确升级夹具/Oracle 版本并评审新的预期结果。

## 环境与运行命令

需要 uv、Git、可用的 Python 3.11；uv 可在首次同步时下载 Python。所有命令从仓库根目录执行。

WSL 中若仓库位于 `/mnt/c`、`/mnt/d` 等 Windows 挂载目录，建议先设置 `export UV_PROJECT_ENVIRONMENT="$HOME/.cache/reproagent-golden-pandas/venv"`，将实验环境放在 Linux 文件系统，以减少大量依赖文件的安装开销。等待同步完成后再顺序执行后续命令。

```sh
uv sync --locked --project tests/e2e_cases/case_pandas_csv_dtype --python 3.11

# 原始触发：预期退出码 1，必须出现指定 float64 业务断言。
uv run --locked --project tests/e2e_cases/case_pandas_csv_dtype python tests/e2e_cases/case_pandas_csv_dtype/reproduce.py

# 完整验收：先证明原始失败稳定，再在副本修补并验证三项断言。
uv run --locked --project tests/e2e_cases/case_pandas_csv_dtype python tests/e2e_cases/case_pandas_csv_dtype/run_case.py

# Oracle 回归测试。
uv run --locked --project tests/e2e_cases/case_pandas_csv_dtype python -m unittest discover -s tests/e2e_cases/case_pandas_csv_dtype -p test_fixture.py -v
```

环境固定为 Python 3.11、pandas 2.2.3、NumPy 1.26.4，传递依赖版本与下载哈希见 `uv.lock`。准备依赖后，固定脚本本身不使用网络。完整验收入口会检查实际版本，版本错误、依赖导入失败或其他报错不能算作原始故障复现。

成功重演应输出 `PASS: original failure reproduced 3 times; frozen Oracle passed 3/3.` 并退出 0。原始脚本始终保留缺陷；补丁只应用到系统临时目录中的副本，不修改仓库样例或 Oracle。环境错误、哈希变化、错误特征不匹配、补丁越出允许范围或任何断言失败都会让验收失败。

## 证据与后续模块接入

每次重演保存在 `var/golden-pandas-case/<run_id>/`，该目录由 Git 忽略：

- `baseline-1.log` ~ `baseline-3.log`：三次原始 stdout / traceback；
- `baseline-oracle.json`：原始三项断言结果 `[false, false, true]`；
- `repaired.log`、`verification.json`：修复后类型、缺失值输出和 3/3 通过的逐项证据；
- `changes.patch`：本次实际应用的参考补丁；
- `result.json`：环境、bundle hash、基线次数、前后断言及最终状态；另有补丁检查日志。

重演器把 Oracle 和输入复制到工作区外的独立目录，前后检查冻结哈希。它是 M0 固定夹具的本地验收工具；全新容器中的只读挂载、防篡改裁决及正式 `VerificationRunner` 由 Issue #25 实现。

Part 1 可消费输入和三项断言 JSON 展示前后对比；Part 2 可用 `case.json` 中的命令、错误签名和预期结果建立流水线桩；Part 3 修补 `load_csv(path)` 时只允许改候选代码；Part 4 后续将同一输入及 Oracle 注入 BaselineRunner / IndependentVerifier。可单独执行 Oracle：

```sh
uv run --locked --project tests/e2e_cases/case_pandas_csv_dtype python tests/e2e_cases/case_pandas_csv_dtype/oracle.py --candidate tests/e2e_cases/case_pandas_csv_dtype/reproduce.py --csv tests/e2e_cases/case_pandas_csv_dtype/sample.csv
```

上述命令针对原始候选，预期退出 1 并报告 1/3 通过；修复后的候选应退出 0 并报告 3/3 通过。

## 2026-12-08 本地验收记录

实际环境为 Ubuntu 22.04 / WSL 2、Python 3.11.15、pandas 2.2.3、NumPy 1.26.4，使用 uv 0.11.8 按锁文件创建独立环境。

| 完成标准 | 实测结果 |
| --- | --- |
| 完整输入、触发脚本、冻结 Oracle 与参考修复 | 已提供固定 7 行 CSV、原始脚本、3 项独立断言、冻结清单和单行参考补丁 |
| 原始代码稳定触发指定失败 | 三次运行均退出 1，输出 `id.dtype = float64`，并出现预期 `AssertionError`；原始断言为 `[false, false, true]` |
| 应用参考补丁后三项断言全部通过 | 对临时副本执行 `git apply --check` 和真实应用，修复脚本退出 0；结果为 `Int64`、两处 `<NA>`、整数值与行顺序不变，Oracle 3/3 通过 |
| 冻结资产与原始样例不被修改 | 重演前后哈希一致，参考补丁只修改副本的 `reproduce.py` |
| 回归测试 | `Ran 6 tests ... OK`，无跳过；错误修复及冻结资产漂移均被拒绝 |

运行证据保存在本地 `var/golden-pandas-case/<run_id>/`，验收日志保存在 `var/issue10-validation/`，均由 Git 忽略。
