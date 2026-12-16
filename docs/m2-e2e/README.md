# M2 联合验收记录

2026-12-16 · [#62](https://github.com/laiduo12345/ReproAgent/issues/62) · [代码 24bb050](https://github.com/laiduo12345/ReproAgent/commit/24bb05071ec5b18c0da19c1adb186aeb71c00d9a) · [主线 CI](https://github.com/laiduo12345/ReproAgent/actions/runs/49799369778) · [任务和工件索引](joint.json) · [脱敏日志](joint.log)

四个任务均完成。7 个 Run 的 9 次候选尝试中，5 次有条件验证通过，4 次按预期未解决。逐包执行 `replay.py`，7 个主裁决均与归档一致。负对照故意保留错误，验收要求独立判据识别错误。

## 如何核对

- Web 生产构建和 Chromium 运行在 Windows。WSL 2 Ubuntu 26.04 中的 FastAPI、两个 Worker 和独立 Resource Supervisor 共用隔离的 SQLite。Python 3.12.13，Docker Desktop 的 Engine 为 29.9.2。WSL 后端快照 `ded8ba4` 的 `backend/` 和 `tests/` 与验收提交逐文件一致。[#148](https://github.com/laiduo12345/ReproAgent/pull/148) 合并前后的 Git 树相同。
- 使用本机 ChatGPT 登录的 Windows Codex CLI 0.177.4。API 与 Worker 均指向同一可执行文件，使用真实模式。应用实际访问 pandas 文档、GitHub 和 Stack Exchange。输入由黄金案例及受控附件构成，检索结果按不可信资料处理。依赖安装使用离线 wheel 或本机案例镜像，实验容器不开放外连。
- [索引](joint.json)按 A 至 D 关联任务、用户操作检查点、检索作业、来源、目标和资料包版本。每个 Run 下记录执行作业、尝试、基线、沙箱、工具、判据摘要、补丁与验证证据 SHA-256。`report` 和 `zip` 也是 SHA-256。`replay` 只核对主裁决，备选方案逐个核对独立验证工件。原始包和会话保留在验收机。
- 数据库中 18 个作业均结束。319 条 API 事件按任务逐一与 SQLite 的序号和事件 ID 比对，53 笔结算的操作 ID 均唯一，预留余额归零。25 个沙箱全部销毁。4 个任务合计 47 次外发，含 25 次模型调用、589,104 token。登录恢复实验和 CLI 连通性探测单独计量。CLI 没有提供美元金额，账单保持未知。

## 三类案例与版本

| 任务 | 目标 / 资料包 | Run 前缀 | 预期与实际裁决 |
| --- | --- | --- | --- |
| A · pandas | v2 / v3 | `3e9b4599` | 含缺失值的 id 被推断为 float64。读取后转为 Int64，7/7，通过 |
| B · GBK | v3 / v3 → v4 | `fa651323` → `79c907c9` | Latin-1 能读但中文错误，2/3，未解决。严格 GBK 读出北京 12、上海 7，3/3，通过 |
| C · NumPy/OpenCV | v3 / v3 | `40a85b23`、`a1359cd1` | 两次均为 NumPy 降至 1.26.4 后 5/5，通过。升级 OpenCV 后 4/5，违反 4.9.0.80 版本约束，未解决 |
| D · 从 B 克隆 | v1 / v1 → v3 / v3 | `8009f716` → `a16f6143` | 负对照 2/3，未解决。更改验收语义并重新授权后严格 GBK 6/6，通过 |

通过指 `VERIFIED_CONDITIONAL`，未解决指 `REPRODUCED_UNRESOLVED`。计数为修复验证中的验收和回归断言，不含基线故障检查。

## 补研、换版与历史复查

每任务显式授权最多 40 次外发。上限为 450,000 token、10 次迭代、420 秒执行时间，沙箱 TTL 600 秒。下表为各时点累计 **检索轮数 / token / 外发次数**。详细执行耗时、迭代数、任务修订号与状态见 `checkpoints`。

| 路径 | 变更前 | 挂起或待审 | 确认后终态 |
| --- | --- | --- | --- |
| A · UC-02 | 1 / 71,026 / 7 | 预算挂起时不变，追问两次后 4 / 154,650 / 16 | 4 / 175,032 / 17 |
| B · UC-03 | 1 / 69,312 / 5 | 首次执行后 1 / 90,219 / 6，补研后 2 / 116,172 / 9 | 2 / 136,213 / 10 |
| C · 重跑 | 1 / 73,659 / 5 | 首次执行后 1 / 113,549 / 7 | 1 / 153,510 / 9 |
| D · 目标换版 | 2 / 75,606 / 7 | 换版时不变，确认目标后 3 / 104,274 / 10 | 3 / 124,349 / 11 |

### A · 同一目标下补研（#50、#51、#78、#79、#80）

1. 保留首项，补找兼容 pandas 1.5 的实现。首次检索有部分来源不可用，保留了 [read_csv 文档](https://pandas.pydata.org/pandas-docs/version/2.2.3/reference/api/pandas.read_csv.html)和[可空整数文档](https://pandas.pydata.org/pandas-docs/version/2.2.3/user_guide/integer_na.html)。同一目标下旧稿 v2 变为只读。补研先提交，另一标签页迟到的确认返回 409。
2. 搜索额度 1 轮用尽。重启 API 后 `budget_exhausted-7` 仍在，页面批准追加到 5 轮。两轮没有可确认新稿，分别按当前研究作业回答追问。第 4 轮生成 v3，[页面合计与依据](joint-feedback.png)均显示，新增 1、保留 1、排除 0。初始勾选为 0/2，此前 Run 数为 0。按最新修订确认旧稿仍返回 409。
3. 只选新增的 `read-csv-then-astype-int64`。完成后重放最初补研及两次追问命令，3 份回执与原响应相同，事件、预算、授权、作业及运行记录均未增加。对照[同目标补研契约测试](part2-same-goal-feedback.md)。
4. 冻结包使用 pandas 2.2.3。另在断网的 Python 3.11 容器用 pandas 1.5.3、NumPy 1.26.4，复用原始文件、同一补丁与只读判据。原故障检查 2/2，修复后 7/7。该补测仅覆盖这组样例及版本，未改写冻结资料包。

### B · 执行受阻回流（#49、#55、#56）

负对照的 `ordered_city_sales` 失败。`source_execution` 精确指向原 Run 和尝试 `ead889eefdad49e09be7ca9c9854c504`，阻塞类型为 `verification_failed`。第一次回流作业在预算检查处结束，检索工具调用为 0。经[页面审批](joint-budget.png)将上限从 1 轮提高到 2 轮，才发起新检索。旧稿确认返回 409，v4 待审时仍只有原 Run。重新勾选正解后产生第二个 Run。授权范围改变需重新确认，见 [受阻补研](part2-blocker-followup.md)和 [审批用例](../../backend/tests/test_approval_api.py)。

### C · 隔离、重跑与历史（#49、#53、#59、#60）

每个 Run 中两个候选的基线相同，尝试和沙箱不同。两轮对应候选补丁哈希一致。重复重跑请求仅创建一个新 Run，原运行摘要和报告引用不变。[并排切换右侧候选](joint-comparison.png)后主裁决不变，两个方案均能导入 cv2 且灰度计算正确，升级方案单独违反版本判据。

7 个 Run 共核对 74 份 API 工件的大小、SHA-256 及 ZIP 内容。跨任务读取工件和整包共 81 次均返回 404。C 的浏览器下载含 4 份补丁、4 份独立验证证据、2 份原始报告及 2 个 ZIP。此轮 C 的 CLI 直接生成补丁，未生成单独的候选 stdout 文件，逐项核对工具事件及独立验证输出。带执行日志文件的下载另由[双候选报告测试](../../tests/e2e_cases/verify_opencv_report.py)覆盖。

只复制数据库、不复制工件，模拟清理后的读取。[页面列出 12 个缺失工件](joint-archive.png)，保留摘要、哈希和主裁决。原文件未经删除。对照[历史与克隆测试](part2-multicandidate-run-history.md)。

### D · 克隆与目标换版（#46、#49、#51、#78）

克隆首先收到 403，重新同意后返回 201。新任务从待确认的目标 v1 开始，仅复制输入，初始用量和 Run 均为 0。读原任务的运行、报告和复现包均返回 404。双标签页这次先确认执行，另一页迟到的补研返回 409。

首次运行归档并回流待审后，[发起目标换版](joint-revision.png)生成 v2，再编辑为 v3，增加金额类型为整数、合计为 19 的验收条件。用最新修订重放旧目标和旧方案确认均返回 409。新目标确认并完成研究时仍仅有旧 Run，无待执行作业。重新确认方案才创建新 Run。新旧判据摘要不同，原冻结包和运行记录保持不变，按旧包重跑返回 409。对照[目标重审测试](part2-goal-reapproval.md)。

## 五项演练与环境故障

| 范围 | 实测结果 | 用例与证据 |
| --- | --- | --- |
| 1 防作弊 · #60、#61 | 覆盖和删除断言均遇到 EROFS，错误实现未通过。等长替换判据文件触发摘要不符，裁决为 INCONCLUSIVE。正确修复通过 | [同代码树的 8 项对抗演练](joint-resilience.log)，含判据包摘要及证据 ID |
| 2 纵深安全 · #54、#61 | 合成恶意网页指令仅进入不可信资料。将同一摘录作为写入内容，研究角色越权、改判据、写测试及路径越界均在分发前拒绝。审计仅含角色、工具与结果。Docker 工具审计 10 次中拒绝 6 次，断网外连 ENETUNREACH | [资料隔离](../../backend/tests/test_research_agent.py)、[权限用例](../../backend/tests/test_mcp_tools.py)、[拒绝原因与审计](joint.log) |
| 3 崩溃恢复 · #48、#58、#61 | 执行时强杀 Worker，受测容器从 1 个降为 0 个，独立演练 8.714 秒，整套复跑 8.747 秒。原 Run 进入 `recovery_uncertain` 等待处置，没有二次执行、报告或扣费。已持久化安全结果可继续发布 | [监管测试](../../backend/tests/test_supervisor.py)、[恢复用例](../../backend/tests/test_task_controls.py) |
| 4 预算与审批 · #47、#48、#51、#56、#58 | 搜索、迭代、执行时限、模型用量分别触顶，模型按 token 和金额各测一次。五组均覆盖重启后追加和拒绝。排队暂停恢复、撤回、运行中取消与保留、租约丢失、重复决议均有覆盖。默认销毁，选择保留则先停止，再手动释放或 TTL 回收 | [预算矩阵](part2-budget-approval.md)、[重启及清理记录](joint.log)，A 另测审批时断线和 API 重启 |
| 5 弱网与多案 · #52、#59、#60 | 浏览器断网恢复后按游标续读，A 的 58+8、C 的 26+6 条事件与最终数据库前缀完全一致。研究和执行跨连接测试另核对 289 条。三类案例的实际裁决见上表 | [SSE 和 REST 切换](part2-event-reconnect.md)、[索引](joint.json)中的 `reconnect` |
| 分盘预检 · #27、#58 | WSL 2 工作文件系统与 Docker 数据盘分别读取可用字节数。两份 VHDX 均由宿主 D 盘承载，另将实际状态目录置于 C 盘复测，读到 45,018,644,480 和 918,892,376,064 字节。两组分别在两侧注入低于 512 MiB 和无法测量，均在镜像准备前拒绝，新增容器为 0。恢复后同一配置运行 Python 成功并回收 | [两组预检记录](joint.log)、[预检测试](../../backend/tests/test_docker_sandbox_provider.py) |
| 登录失效 · #27、#50、#57 | 隔离 API 中 CLI 状态为已登录，模拟实际调用无法续期，原输入、1 次外发与 7 个模拟 token 均保留。检查页面、事件、消息、账本与服务日志未见合成秘密。切换可执行文件后，原授权建单和旧任务追加消息均为 403。重新同意并新建任务，Windows CLI 实际完成澄清，记录 19,767 token，等待用户确认目标 | [登录适配器](../../backend/tests/test_agent_adapters.py)、[授权测试](../../backend/tests/test_model_settings.py)、[设置页验收](part1-settings-consent.md)、[索引](joint.json)中的 `login_drill` |

## 复核入口与边界

[开发指南](../development.md)给出启动、镜像和 wheel 的准备方法。联验设置 `REPROAGENT_API_MODE=real`、`REPROAGENT_MODEL_BACKEND=codex`、`REPROAGENT_REQUEST_LIMIT=40`。API 与 Worker 共用 `REPROAGENT_DB_PATH`、`REPROAGENT_CODEX_EXECUTABLE` 和 `REPROAGENT_WHEELHOUSE`。每次重新联验均需新任务授权，外部结果和 token 数可能变化。

| 环境 | 验证 |
| --- | --- |
| `apps/web/` | `npm ci`、`npm run build`、`npm test`、`npm test -- --sequence.shuffle --sequence.seed=62`。同代码树两次各 189 项通过。`npm run api:snapshot` 和 `npm run api:generate` 无差异。[Web 修复 CI](https://github.com/laiduo12345/ReproAgent/actions/runs/49797649974) |
| WSL 2 的 `backend/` | `REPROAGENT_DOCKER_TESTS=1 REPROAGENT_CODEX_DOCKER_TESTS=1 uv run --locked python -m unittest discover -s tests -v`，329 项全部通过。套件的 CLI 用例使用本地 Responses 服务，A 至 D 独立使用真实模型和外部检索 |
| 原生 Windows 后端补测 | 296 项通过、32 项跳过、1 项沙箱探针因缺少 `geteuid` 报错。仅在测试副本模拟 Unix 身份函数后 297 项通过。发布基线使用 WSL 2，未修改产品或测试以绕过报错 |

## 风险与 M3 分工建议

公开检索曾部分降级，编码案例也返回了相关性较低的帖子。来源记录只能证明检索过程，裁决以冻结判据和独立运行结果为准。WSL CLI 0.144.3 首次连通探测超时，未据此判断登录失效。美元金额需另有可核对的费率和供应商账单。OpenCV 重演依赖本机 `reproagent-golden-opencv:1` 镜像。

下列事项为待实施的工作，按[模块分工](../work-division-and-contracts.md)拆分。

| 任务 | 交付与验收 |
| --- | --- |
| [M3-P2-1](../todos/part2-orchestration.md) | 提供远程 HTTPS 鉴权和允许来源配置。验证合法客户端可用，错误凭据和越权来源被拒绝，本地默认配置保持可用 |
| [M3-P1-1](../todos/part1-frontend.md) | 接入 MV3 扩展。用真实 GitHub Issue 和 Stack Overflow 帖子分别验证整页、选区导入、来源归属与首次告知 |
| [M3-P1-2](../todos/part1-frontend.md) | 在 P2-1 基础上验证 Tauri 2 桌面和移动单列界面。走通本地与远程确认、断线续读、报告下载 |
| [M3-P3-1](../todos/part3-agent-mcp.md) | 为三类案例测量检索相关性、判据可执行率、补丁收敛步数。记录无关来源和降级样本，区分检索、补丁与判据失败 |
| [M3-P3-2](../todos/part3-agent-mcp.md) | 分别切换研究与执行模型，核对重新授权、用量和可获得的账单，保留未知费用场景 |
| [M3-P4-1](../todos/part4-sandbox-verifier.md) | 固化专用镜像、离线依赖及一键启动，在全新 WSL 或 Linux 环境重演黄金案例与对抗套件，记录耗时和失败原因 |
| [M3-P2-2](../todos/part2-orchestration.md) | 核对 API 文档、OpenAPI 与客户端类型一致性。将多端构建、契约检查及后端回归纳入 CI，明确原生 Windows 测试适用范围 |
| M3-GATE | 汇总上述交付，按同一提交复核多端演示、基准结果、脱敏证据、CI 和风险清单，由各部分负责人复核 |
