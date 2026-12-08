# Docker 沙箱最小 PoC（Issue #9 / M0-P4-1）

本原型验证 [Issue #9](https://github.com/laiduo12345/ReproAgent/issues/9) 的容器安全基线及“创建 → 断网执行 Python → 导出文件 Diff → 销毁”闭环。入口为 `reproagent.infrastructure.sandbox.poc`，实现位于 `backend/src/reproagent/infrastructure/sandbox/`，使用 Python 标准库调用 Docker CLI，无新增项目依赖。

这是独立、固定工作负载的 M0 实验入口，尚未接入 API、Worker 或 Agent。正式 `SandboxProvider`、主机资源体检及快照克隆属于 #24；共享 `domain/ports.py` 仍由 Part 2 维护。后续 Agent 调用必须遵循 `ToolGateway → PolicyGuard → SandboxProvider`，不能把此实验入口直接注册成执行工具。参见[架构分工与模块契约](work-division-and-contracts.md#3-五大核心契约与依赖边界)。

## 环境条件

- Linux 或 WSL 2，Python 3.12+、uv、Git（补丁重演测试使用 Git）。Windows 原生 Python 会明确拒绝运行容器实验。
- 可访问本地 `unix:///var/run/docker.sock` 的 Docker CLI / Linux Docker Engine；本 PoC 不使用远程 Docker context。运行前以 `docker info` 确认权限和服务状态。
- cgroup v2，启用 CPU、memory、swap、pids 控制器，保留 Docker 默认 seccomp。环境不支持这些限制时验收失败，不降低隔离条件继续运行。
- 一次仅创建一个容器，固定配额为 0.5 CPU、128 MiB 内存、禁用 swap、32 PID；另有 16 MiB 工作区和 8 MiB 临时目录的容量上限，两者占用也受内存配额约束。宿主机还须为操作系统和 Docker 留出资源，建议至少 1 CPU、1 GiB 可用内存和 1 GiB 可用磁盘。
- 首次准备允许 Docker Engine 从固定的官方镜像引用 `docker.io/library/python:3.12-slim-bookworm` 拉取镜像。已有缓存时可完全跳过拉取。

普通用户若没有 Docker socket 权限，应由本机管理员按既定运维方式提供权限；不要把 socket 改为全员可写。本次 WSL 验证使用 root 作为宿主机控制进程，容器内始终为 `10001:10001`。

## 运行与产物

以下命令在 Linux / WSL 的仓库目录执行。

```sh
cd backend
uv sync --locked

# 首次运行：由控制平面准备固定官方镜像，再运行断网实验。
uv run --locked python -m reproagent.infrastructure.sandbox.poc --pull

# 后续运行：仅使用本地镜像，不发起拉取；缺少镜像时明确失败。
uv run --locked python -m reproagent.infrastructure.sandbox.poc
```

准备期联网仅用于 Docker 拉取该公开镜像，不运行联网容器，不安装任意依赖，也不执行用户提供的下载脚本。实验容器从创建起即使用 `--network=none`，不经历开放网络的窗口。这是本 PoC 对“准备期受限联网 → 运行期断网”的实现；通用依赖准备及受控缓存留给后续阶段。

镜像拉取不使用宿主机 Docker 登录凭据或客户端代理配置；Docker Engine 自身配置的 registry mirror / 出站代理仍由本机管理员管理。每次容器创建使用解析后的不可变镜像 ID，并在证据中记录原始引用、ID 和 RepoDigest。

成功时输出 `PASS: 19 checks; containers removed.`，退出码为 0。失败、超时或 Ctrl+C 返回非零并写出原因，不将部分检查通过视为验收成功。

每次运行生成唯一的 `var/sandbox-poc/<run_id>/`：

| 文件 | 内容 |
| --- | --- |
| `result.json` | 成功/失败、Docker 环境、镜像 ID/摘要、19 项检查、容器内运行证据、清理结果 |
| `changes.patch` | 固定工作负载实际修改、新增、删除文件的 unified diff；仅在执行和验证成功后导出 |

工作负载在容器的临时工作区创建 `answer.py` 和 `removed.txt`，将输出从 `41` 改为 `42`，新增 `created.txt`，删除 `removed.txt`，读取文件前后内容生成补丁，并实际运行修改后的 Python 脚本。容器内导出的补丁内容通过标准输出返回控制平面，再保存到本地，不挂载宿主机目录。

日志和运行工件位于 Git 忽略的 `var/`。基础镜像作为显式缓存保留；临时容器及其 tmpfs 在每次运行后销毁，不清理其他项目的镜像、容器或卷。

## 安全检查与清理

本原型落实项目 ADR-04 的最小权限和隔离要求，参考 NIST SP 800-190 的容器风险管理方向。参数含义见 [Docker 容器运行文档](https://docs.docker.com/engine/containers/run/)、[资源限制](https://docs.docker.com/engine/containers/resource_constraints/)与 [none 网络驱动](https://docs.docker.com/engine/network/drivers/none/)。

| 隔离项 | 配置与实际检查 |
| --- | --- |
| 非特权身份 | `--user 10001:10001`；容器内核对 UID/GID |
| 能力与提权 | `--cap-drop=ALL`、`--security-opt=no-new-privileges`；检查 `CapEff/CapPrm/CapBnd=0`、`NoNewPrivs=1`、`Seccomp=2` |
| 资源 | `--cpus 0.5 --memory 128m --memory-swap 128m --pids-limit 32`；同时核对 Docker 配置与容器实际 cgroup 文件 |
| 网络 | `--network=none`、不映射端口；检查仅有 `lo`，向文档保留地址 `192.0.2.1:443` 连接返回 `ENETUNREACH` |
| 文件系统 | 根文件系统只读，仅 `/workspace`、`/tmp` 为受容量限制的 `noexec,nosuid,nodev` tmpfs；检查根目录写入被拒绝 |
| 宿主机隔离 | 无 bind mount、Docker socket、额外设备、宿主 PID/IPC 命名空间或特权模式 |
| 凭据 | 控制进程为 Docker CLI 构造最小环境、使用独立临时 Docker config，避免客户端自动注入代理环境变量；配置比对及容器探针共同检查。宿主机客户端携带随机测试哨兵，确认未进入容器，不读取或记录真实密钥 |
| 清理 | 唯一运行标签；正常、异常、超时和中断都走 `finally`，仅删除本次标签匹配的容器，再查询确认零残留；清理失败明确记录并判整次失败 |

单次工作负载最多运行 30 秒；Docker 控制命令也设置超时，首次拉取最多等待 300 秒。即使创建请求超时但容器已创建，也会按本次运行标签查找回收。

本进程被 `SIGKILL` 或 Docker Engine 失联时，进程内 `finally` 无法保证物理清理；独立 Supervisor 属于 M2。此时按 `result.json` 中的容器名核查并回收本次容器，不运行全局 prune：

```sh
docker ps -a --filter label=io.reproagent.sandbox-poc
# 确认是本次实验的名称后，替换下面的 <run_id>。
docker rm -f -v reproagent-poc-<run_id>
```

## 回归与验收

在 `backend/` 执行，不需要安装额外测试依赖：

```sh
# 控制平面测试，不需要 Docker；容器测试会明确标记 skipped。
uv run --locked python -m unittest discover -s tests -p test_sandbox_poc.py -v

# 完整验收：先准备镜像，再显式启用真实 Docker 测试。
uv run --locked python -m reproagent.infrastructure.sandbox.poc --pull
REPROAGENT_DOCKER_TESTS=1 uv run --locked python -m unittest discover -s tests -p test_sandbox_poc.py -v
```

完整测试包含宿主机凭据/代理配置隔离、缺少 Docker/错误平台提示、真实容器隔离检查、`git apply --check` 和实际应用增删改补丁、工作负载失败、超时强杀、中断、创建成功但响应丢失、不完整证据拒绝，以及清理失败不能误报成功。负面测试只操作自身唯一标签的容器，最终清理残留。

当前 CI 未运行 Docker 测试，PR 必须补充上述真实环境命令和结果，不能仅凭 CI 绿灯勾选 Issue 完成标准。

### 2026-12-08 本地验收记录

验证环境：Ubuntu 22.04 / WSL 2，Linux 内核 `6.18.33.2-microsoft-standard-WSL2`，Docker Engine `29.1.3`，cgroup v2；控制进程为 Python `3.12.13`、uv `0.11.8`，实验镜像内为 Python `3.12.16`。镜像 RepoDigest 为 `python@sha256:44cf1793efa7c7a476bb0f2cff81443f4a072c90c1cb127e2924933daa3e8c64`。

| Issue #9 完成标准 | 验证结果 |
| --- | --- |
| 非特权 UID/GID、能力剥离、禁止提权与资源限额 | Docker 配置和容器内检查均通过；UID/GID 为 `10001:10001`，CPU quota/period 为 `50000/100000`，memory 为 `134217728`、swap 为 `0`、pids 为 `32` |
| 启动 → 断网运行 Python → 导出 Diff → 销毁无残留 | `--pull` 及缓存运行均通过 19 项检查；仅有 `lo`，出站返回 `ENETUNREACH`，工作负载输出 `42`；补丁通过 `git apply --check` 并实际重演文件增删改；最终标签查询无容器残留 |
| 宿主机敏感环境变量不进入容器 | 随机宿主机哨兵、测试 API Key 和 Docker 客户端代理配置隔离通过，容器环境与固定镜像允许环境完全一致 |
| 可复核的失败清理与回归 | 显式启用 Docker 的完整测试为 `Ran 11 tests ... OK`，无跳过；原有后端健康检查契约通过 |

完整机器证据保存在本地 `var/sandbox-poc/<run_id>/`，测试日志保存在 `var/issue9-validation/`，均不进入 Git。上述结果限定于本次固定 PoC，不代替 M1 Provider 和 M2 对抗压测验收。
