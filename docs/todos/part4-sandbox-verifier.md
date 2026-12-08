# Part 4 TODO｜沙箱运行时、独立验证、资源守护与评测闭环

- **独占目录**：`backend/src/reproagent/infrastructure/sandbox/`、`application/verification/`、`supervisor/`、`tests/e2e_cases/`
- **提交 Scope**：`sandbox`、`verifier`、`supervisor`、`report`、`e2e`（遵守[代码协作规范](../contributing.md)）
- **参考实现**：SWE-ReX / OpenHands Runtime（`SandboxProvider` 抽象）、NIST SP 800-190 容器安全基线、SWE-bench Evaluation Harness & ACM SIGSIM-PADS 独立工件复现规范
- **基线依据**：[架构分工与模块契约](../work-division-and-contracts.md) · [Assignment 2（第 2.6–3.4 节、ADR-04/05/06）](../reference/assignment2/assignment2.md) · [ReproAgent SRS](../reference/srs/ReproAgent_SRS.pdf)

---

## M0｜Docker 非特权沙箱 PoC 与黄金样例夹具

### 阶段目标
在 Linux / WSL 环境跑通符合安全基线的 Docker 沙箱最小原型，锁定沙箱/验证接口契约，准备端到端验证黄金样例。

### 实施清单
- [x] **非特权 Docker 沙箱 PoC（`sandbox`）**：已提供独立运行入口，验证非特权用户、`--cap-drop=ALL`、`--security-opt=no-new-privileges`、CPU/内存/PID 限额、准备期固定官方镜像拉取及运行期 `--network=none`，可导出文件 Diff 并销毁容器。运行步骤与真实验收结果见 [Docker 沙箱 PoC](../sandbox-poc.md)。
- [ ] **契约评审与对齐（`sandbox` / `verifier`）**：联合 Part 2 / Part 3 评审 `domain/ports.py` 中的 `SandboxProvider`、`VerificationRunner`、`ReportBuilder` 方法签名，以及 SQLite `jobs`（租约）与 `sandboxes`（状态、配额、TTL、关联任务）表字段。
- [ ] **首个黄金案例夹具（`e2e`）**：在 `tests/e2e_cases/case_pandas_csv_dtype/` 准备 `sample.csv`、触发 `float64` 异常的原始脚本、预期 `Int64` + `<NA>` 验证断言与标准基线配置，供全组对齐 M1 目标。

### 跨部分配合
- **依赖 Part 2**：评审并消费 `domain/models.py`、`domain/ports.py`（契约 C/D）及 SQLite `jobs`/`sandboxes` Schema。
- **向 Part 3 明确边界**：确认 `SandboxProvider` 暴露给 `ToolGateway` 的原子接口与输出截断/错误返回约定，确保 Part 3 无需触碰 Docker 细节。
- **向全组提供**：`case_pandas_csv_dtype` 标准输入数据与预期输出，作为 M1 联调基准。

### 阶段验收
- 本地 WSL / Linux 可运行最小脚本完成“启动非特权容器 → 断网执行 Python → 导出文件 Diff → 销毁容器”；
- 黄金案例夹具在手工验证下可稳定复现原始报错与修复后通过。

---

## M1｜沙箱提供者、基线冻结、独立只读验证与复现包（单案闭环）

### 阶段目标
完整实现 Docker 沙箱管理、“先证有病、再验证治好”的独立验证闭环及复现包打包，接入 Part 2 Worker 与 Part 3 ToolGateway，跑通 M1 端到端闭环。

### 实施清单
- [ ] **主机体检与 DockerSandboxProvider（`sandbox`）**：实现 `HostPreflightChecker`（检查 Docker Daemon 与可用 CPU/内存/磁盘，不满足返回明确原因或 `ENVIRONMENT_UNSUPPORTED`，FR-13）；完整实现 `SandboxProvider` 抽象（FR-15）与 `DockerSandboxProvider`（唯一 ID、生命周期 `CREATING→READY→ACTIVE→STOPPED/EXPIRED→DESTROYED`、命令流式执行、文件读写/补丁、快照克隆、`git diff` 导出、CPU/内存采样，FR-14），严禁透传宿主机 API 凭据。
- [ ] **BaselineRunner 故障基线冻结（`verifier`）**：在干净容器构建环境（记录环境下载耗时），执行原始触发步骤并核对 `observed_behavior`；稳定复现后冻结不可变 `BaselineExperiment`（快照 + 原始错误日志），未复现直接判 `NOT_REPRODUCED` 并终止修复流程（FR-16）。
- [ ] **OracleFreezer 与 IndependentVerifier（`verifier`）**：执行前固化 `VerificationOracle` 测试套件并计算 `bundle_hash`；每个候选方案从同一 Baseline 克隆独立沙箱运行（FR-17）；方案修补完成后，拉起**全新验证容器**、注入修改后代码快照并以 **`:ro` 只读挂载**冻结 Oracle，复核哈希防篡改，执行断言与回归测试，独立产出 5 种 `VerificationVerdict` 及三段式判断（环境准备 / 故障复现 / 修复验证）与适用边界说明（FR-19，SRS 7.4）。
- [ ] **ReportBuilder 与 ReproductionPackager（`report`）**：汇总基线日志、`changes.patch`、逐项断言对比表与验证结论生成结构化报告；生成脱敏 `run-manifest.json`（环境镜像、依赖、补丁、Oracle 哈希、重演命令），打包为自包含本地复现包 `.zip`（FR-20/30）并通过 Part 2 `ArtifactStore` 原子发布。

### 跨部分配合
- **对接 Part 2**：实现 `VerificationRunner` 与 `ReportBuilder` 并挂接至 Worker 流水线；将沙箱生命周期与资源采样写回 SQLite `sandboxes` 表和事件流；工件全部交由 `ArtifactStore` 落盘。
- **对接 Part 3**：向 `ToolGateway` 提供真实 `DockerSandboxProvider` 实例，验证 `ExecutionAgent` 的文件读写/补丁/命令执行全部受限于指定容器工作目录。
- **联合验收节点**：参与四方 M1 端到端 Demo，验证 `pandas CSV Int64` 案例产出 `VERIFIED_CONDITIONAL`，且下载的复现包在干净目录可独立重演通过。

### 阶段验收
- 独立 CLI 驱动可不依赖前端/LLM 跑通 `Baseline -> Patch -> Readonly Verifier -> Repro Zip` 完整闭环；
- 独立验证容器内确认无法修改只读挂载的 Oracle 文件。

---

## M2｜带外资源守护、配额隔离与安全对抗测试集

### 阶段目标
交付独立 `Resource Supervisor` 看门狗进程与单机配额/缓存机制，建立覆盖 3 类黄金案例与 3 类破坏性场景的自动化回归套件。

### 实施清单
- [ ] **Resource Supervisor 独立看门狗进程（`supervisor`）**：实现独立运行进程（`uv run python -m reproagent.supervisor`），周期轮询 SQLite `jobs` 与 `sandboxes` 表：
  - 响应任务 `CANCELLING` 与 UI-06 手动停止/释放指令，按用户选择的释放或保留策略物理强杀容器并回写状态（FR-22/25）；
  - 检测 `lease_expires_at` 过期（Worker 崩溃/假死）或容器运行超时，带外强杀孤儿容器并释放资源（ADR-06）；
  - 按配置 TTL 自动清理过期沙箱与临时容器并留存清理日志，同时确保历史报告元数据不受影响（SRS 7.3/7.6）。
- [ ] **单机配额排队、隔离副本与缓存加速（`sandbox`）**：落实单机沙箱并发上限控制（默认并发 `1`，超额交由作业队列等待，对齐 `02-deployment.png` 与 SRS 7.2）；实现基础镜像与 pip/uv wheel 本地受控缓存，记录开启缓存前后的环境启动耗时对比（SRS 7.2/7.5）；验证多候选方案从同一 Baseline 克隆独立副本零相互污染（FR-17）。
- [ ] **扩展黄金案例集（`e2e`）**：补齐 `case_numpy_opencv_compat`（NumPy 2.0 / OpenCV 兼容冲突，保留 OpenCV 回退 NumPy）与 `case_encoding_or_config`（本地编码或配置加载顺序异常），形成 3 类首版代表性基准案例。
- [ ] **安全与韧性对抗测试集（`e2e`）**：
  - 篡改断言对抗测试：模拟方案尝试修改/绕过测试用例，验证 `IndependentVerifier` 识破并拒绝给出 `VERIFIED_CONDITIONAL`（判 `INCONCLUSIVE` 或 `REPRODUCED_UNRESOLVED`）；
  - 沙箱安全对抗测试：验证路径越界读写、非特权提权、运行期外网出站与资源超限均被容器与策略拦截；
  - 崩溃恢复对抗测试：实验执行中途向 Worker 发送 `SIGKILL`，验证 `Resource Supervisor` 在规定时间内回收容器无残留，重启后配合 Part 2 恢复流程正确对齐状态。

### 跨部分配合
- **配合 Part 2**：联调三进程（API + Worker + Supervisor）共用 SQLite WAL 的租约续期、取消接管、并发配额与重启恢复闭环。
- **配合 Part 3**：联合执行安全对抗测试（校验 `PolicyGuard` 与容器双层防御无盲区）及多候选方案真实端到端运行。
- **配合 Part 1**：验证 UI-04 资源/租约实时数据与 UI-06 沙箱停止/释放按钮能真实驱动容器状态变化。

### 阶段验收
- 三大破坏性对抗演练全部通过：杀 Worker 后 15 秒内孤儿容器清零；篡改断言无法骗过独立验证器；断网与资源限额压测通过。

---

## M3｜全量基准评测与一键运行交付

### 阶段目标
完成端到端指标采集、本地一键运维脚本与可复现交付验收，直接支撑 Part III 课程实验报告。

### 实施清单
- [ ] **全量端到端基准评测（`e2e`）**：在统一宿主机环境下对全部黄金案例运行完整工作流，统计端到端成功率、人工介入次数、下载耗时 vs 调度耗时、镜像缓存加速效果与综合开销（SRS 7.2/7.4）。
- [ ] **本地三进程启动与环境自检脚本（`sandbox` / `supervisor`）**：提供一键启动 `API + Worker + Resource Supervisor` 的脚本与 Docker/WSL 环境自检命令，同步更新 [开发指南](../development.md)。
- [ ] **跨环境复现包抽检（`report` / `e2e`）**：抽检导出的 `.zip` 复现包，确认脱敏完整且在干净环境下可独立重演结论。

### 跨部分配合
- **配合 Part 1 / Part 2 / Part 3**：汇总全链路运行指标、失败归因与演示脚本，确认所有文档与验收证据一致。

### 阶段验收
- 全量黄金案例与对抗回归测试记录完整可查；一键启动脚本可在全新 WSL / Linux 环境零额外外部中间件拉起整套服务。
