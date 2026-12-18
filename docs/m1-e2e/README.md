# M1 联合验收 · pandas CSV Int64

2026-12-13，按 [#27](https://github.com/laiduo12345/ReproAgent/issues/27) 的六项标准验收。首页和任务总览各提交一个真实任务，另用已修复输入做负对照。两个正例都在独立验证时通过，裁决只适用于记录中的输入、运行环境和判据。

## 证据索引

| 入口与输入 | 任务 / Run | 结果 | 取证 |
| --- | --- | --- | --- |
| A · 首页 `/`，标准 CSV | `9c6d5d557dd942749f9d8f0b0f684647`<br>`run-9abee7bdefb842ceb482812bfdd04202` | `VERIFIED_CONDITIONAL`，修复断言 9/9 | [记录](a.json) · [录屏](a.mp4) |
| B · 总览 `/tasks`，带标记 CSV | `ce440f2271e340d78894d7b79c923463`<br>`run-6d429df8d9c34cdeacdf18385f851a7b` | `VERIFIED_CONDITIONAL`，修复断言 8/8 | [记录](b.json) · [录屏](b.mp4) |
| C · 首页 `/`，已修复脚本 | `ed993f7065a94233993d89ce1560d044`<br>`run-ad53f877063e4a5bafe2f9c5660152bc` | `NOT_REPRODUCED`，零修补尝试 | [记录](c.json) · [录屏](c.mp4) |

记录中的 `goal`、`package` 为按钮确认响应，`reviewed_draft` 保留审阅时的引用。由 `jobs` 连接研究作业和执行 Run。按 `selected`、`attempts` 核对候选和尝试，再用 `report`、`patch`、`zip` 校验下载。录屏仅含本次验收的浏览器内容，压缩了等待时间。原始包、数据库和模型会话不入库。

### 运行环境与预检

- 基线 [2ec3163](https://github.com/laiduo12345/ReproAgent/commit/2ec316306ba6aabc080d77dff704afc3e258dbd5) 已含 #92。首次在 Ubuntu 中直接检查 Docker Desktop 的 `/var/lib/docker` 失败。修复前沙箱套件 8 项中 5 项报错、1 项失败。修复后独立核对工作发行版状态目录和 Docker 数据盘，含新增回归的 9 项全通过。
- 运行代码 [c16f8a0](https://github.com/laiduo12345/ReproAgent/commit/c16f8a0313e0a3b001db28a3b67a268514fde8cc)。A 的目标建单、附件和澄清在修复前完成，研究前已重启 Worker 加载修复。API 和 Web 逻辑未变。所有正式研究、执行和独立验证均使用修复版本。
- Windows 上的 Chromium、Node 24.18.0 和 Vite，WSL 2 Ubuntu 26.04、Python 3.13、Docker Desktop 引擎 29.9.2。API 和独立 Worker 使用 `real`，共用隔离 SQLite。本轮使用[验收时的旧版模型后端](https://github.com/laiduo12345/ReproAgent/blob/a42137cfe92a4bfe0c0d8cabf6aa1258659a4c19/docs/m1-e2e/README.md#L19)及离线依赖。实验镜像为 `docker.io/library/python:3.11-slim-bookworm`，pandas 2.2.3、NumPy 1.26.4。A 另指定了四个传递依赖版本，按 PyPI 发布摘要校验后与锁文件所需的 wheels 一起冻结。[包内 wheel 摘要](wheels.json)列出可选文件，具体要求见每份记录的 `environment`。

### 外发授权与请求预算

在首页取消首次授权，API 返回 `403 outbound_consent_required`，任务列表保持为空。再次提交并同意后才建单。受控预检对真实 API 和共享额度策略计数，在模型、URL 导入、社区检索与文档读取接口使用替身。先确认有授权时计数会增加，再检查耗尽时的增量。下表按调用接口次数统计，社区检索一次占两份请求额度。

| 受控预检 | URL 导入 | 模型 | 社区检索 | 文档读取 |
| --- | ---: | ---: | ---: | ---: |
| 无授权 | 0 | 0 | 0 | 0 |
| 已用 6/6，含一次导入失败 | 1 | 2 | 1 | 1 |
| 耗尽后再次尝试，各接口新增 | 0 | 0 | 0 | 0 |

模型可接收样例对话、附件片段、公开资料与可写文件片段。检索可能向 GitHub 和 Stack Overflow 发送公开讨论链接或目标关键词，并访问官方文档。授权记录包含时间、范围摘要及上限。受控预检不发出真实请求。

**本轮累计扣减 40/100。** 正式任务 A、B、C 分别为 9、9、8，异常任务分别为 2、5、4。另有 3 次来自首次环境排查（任务 `771c34f4c93e425a8c6f75fa7d6470c6`）。首次环境排查中遇到连接和认证失败，更换模型配置后用新数据库重新授权。逐任务上限为 20，失败及重试计入。跨库累计通过只读核账完成，不代表 Token 或费用。

### 输入、确认与研究

1. 从[黄金案例](../../tests/e2e_cases/case_pandas_csv_dtype/)取 `sample.csv` 和 `reproduce.py`。只在上传副本中让 `load_csv` 用 `path.read_bytes()` 读取一次，打印 `sample.sha256 =` 和 SHA-256，再把这些字节经 `io.BytesIO` 交给 pandas。故障签名为 `id.dtype = float64`，首条命令为 `python -I -B reproduce.py`。B 只把 Ada 的 id 从 101 改成 27121301。C 使用 A 的样本和已显式指定 `dtype={"id": "Int64"}` 的脚本。
2. 每份记录的 `sample_sha256` 对应上传响应、冻结 Oracle 文件引用、容器基线输出和 ZIP 内实际字节。A 与 C 的四处摘要相同，前缀为 `4b0a545e`。B 的四处摘要一致，前缀为 `76a5c400`。B 的基线标准输出含 `27121301.0`。
3. 确认目标前未创建研究作业。确认方案前只完成研究，无执行作业和 Run。旧修订号对两次确认都返回 409。B 更新目标后用当前修订号提交旧版目标，仍返回 `stale_confirmation`。每次有效方案确认只创建一个 Run。
4. 先订阅 SSE，在首条 `research.progress` 后断开，再以 `Last-Event-ID` 续传到 `report.ready`。分页读取历史，按原顺序逐条比对整个事件信封。三次均无遗漏和重复，历史各多一条尾部完成事件。研究阶段通过 `job_id` 关联，执行阶段使用 `run_id`。

### 独立验证与重演

ResearchAgent 检索到 pandas 2.2.3 的 [read_csv 参数](https://pandas.pydata.org/pandas-docs/version/2.2.3/reference/api/pandas.read_csv.html)与[可空整数说明](https://pandas.pydata.org/pandas-docs/version/2.2.3/user_guide/integer_na.html)，生成候选和 Oracle。A、B 均从基线退出码 1 和 `float64` 故障开始。ExecutionAgent 在 Docker 内修补，两个补丁摘要一致，均在读取时指定 id 的 `Int64` 类型。独立验证器在新断网容器中运行只读 Oracle，验证类型、缺失值位置与 `<NA>`、整数值、行序和 name 列。C 的基线退出码为 0，输出 `Int64`，无补丁，修复验证为 `NOT_RUN`。

从三个报告页下载基线日志、原始报告、复现包和存在的补丁。核对字节数与摘要，逐字节比对包内报告、日志和补丁。改用其他任务号请求对应报告工件与 Run 的 ZIP，均返回 404。重演使用原始下载包，允许预装同一镜像，容器断网，不依赖仓库、原数据库或宿主 wheel 目录。

```sh
# 在 Linux 或 WSL 2 中，将 ZIP 设为报告页下载文件的绝对路径。
sha256sum "$ZIP"
docker image inspect --format '{{.Id}}' docker.io/library/python:3.11-slim-bookworm
work=$(mktemp -d)
python3 -m zipfile -e "$ZIP" "$work"
(cd "$work" && env -u PYTHONPATH -u REPROAGENT_DB_PATH -u REPROAGENT_WHEELHOUSE /usr/bin/python3 replay.py)
```

三次重演脚本均退出 0，输出逐项匹配包内 `replay-plan.json` 的 `expected`，包括负对照的未复现裁决。原始 ZIP 含输入、原始日志和离线依赖，留在验收环境，仓库提供脱敏记录及摘要。

### 首次研究异常

[异常证据](research.json)来自隔离数据库。用 API 建单、编辑并确认目标，调用真实 Worker，随后在 Web 研究页刷新并复查。三个任务都只有一个研究作业，`GET /plan` 返回 404，尝试确认方案返回 409，执行作业与 Run 均为零。

| 触发方式 | 研究结果 | 刷新后的页面 |
| --- | --- | --- |
| 真实检索唯一标识 `RA27ZQCSVIntMapping9bd174eb`，未取得可核对来源 | `not_found` | [提示补充版本或链接](empty.png) |
| 真实检索及模型，缺少业务缺失编码字典和样本 | `needs_input` | [提出六项追问](need.png) |
| 受控故障，仅将该 Worker 的外部检索代理指向不可用的本机端口 | `failed` | [提示排查模型或检索配置](failed.png) |

### 回归与后续

- 在 `backend/` 运行 `REPROAGENT_DOCKER_TESTS=1 uv run --locked python -m unittest discover -s tests`，169 项通过，无跳过。结束后按 `io.reproagent.sandbox` 标签检查，无残留容器。
- 在 `apps/web/` 运行 `npm test`，6 个文件的 91 项测试通过，`npm run build` 成功。
- [M2 清单 #62](https://github.com/laiduo12345/ReproAgent/issues/62) 已补入 WSL 分盘资源预检与模型认证失败后的重新授权。最新提交的 [CI 检查](https://github.com/laiduo12345/ReproAgent/actions?query=branch%3Adocs%2Fm1-e2e-verification) 由交付 PR 逐项链接。
