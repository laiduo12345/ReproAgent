# 开发指南

对话和研究页共用流式 Markdown。查看长回复时上翻可停止跟随，使用「回到底部」继续跟随。确认意图会打开审阅卡，点击卡片后才提交当前目标。

源码开发时，后端需要 Python 3.12 及以上和 uv，前端需要 Node.js 22.12 及以上和 npm。使用仓库中的锁文件安装依赖。使用完整主机包时可以跳过这些步骤。

[M2 联合验收记录](m2-e2e/README.md)汇总五项演练、历史模型联调与外部检索、三类案例、补研换版、重跑和复现包核对结果。

## 完整主机包

### 首次启动

从可信渠道获取同一版本的安装包及校验值，先比对 SHA-256。Linux 使用 `sha256sum`，Windows 使用 `Get-FileHash`。测试构建使用本地签名，未作 Windows 发布者签名。安装包提供 Web、服务端、Python、Git、Python 3.12 实验镜像和材料处理镜像。首次启动可离线进行。访问模型、下载公开材料及获取额外的 Python 版本或依赖仍需相应的服务与授权。

| 主机 | 准备 | 启动 |
| --- | --- | --- |
| Windows x64 | WSL 2 的 Ubuntu、Docker Desktop 的 Linux 容器和该发行版的 WSL 集成 | 双击 `ReproAgent-Setup.exe`。有多个发行版时选定一个并一直使用它。托盘管理器可启动、停止、重启、诊断及打开数据目录。连接已有站点用下文的 Tauri 客户端 |
| 原生 Linux x86-64 | glibc 系统，当前用户可用 Docker CLI 与本机 `/var/run/docker.sock` | 在 Linux 文件系统执行 `tar xzf ReproAgent-linux-x86_64.tar.gz`、`cd reproagent`、`./reproagent up`。无桌面时按提示通过 SSH 转发到本机端口 |

Docker 需启用 cgroup v2、seccomp、CPU、内存、交换空间和进程数限制。工作台默认使用 `http://127.0.0.1:8020`，初次遇到占用会另选端口。以启动器显示为准。进入「设置」配置模型及两种角色的默认值。诊断只检查本地配置和凭据可读性，模型网络连通性通过工作台测试。关闭浏览器后任务继续运行。系统或 WSL 关机后重新运行同一入口。

### 启动前的环境检查

Windows 管理器打开时读取 WSL 版本，优先使用曾经选定的发行版。多个可用发行版且没有历史选择时，请手动选定。点击「启动」时会先从所选 Linux 环境检查 CLI、Socket、Docker 引擎、资源限制和磁盘。缺少本机连接时，管理器尝试启动默认路径下的 Docker Desktop，等待引擎就绪再复查。完成提示中的操作后点「重新检测」，通过后点「启动」。重新检测会刷新发行版列表，不会启动实验或切换版本。

| 提示 | 建议操作 |
| --- | --- |
| 没有发行版或仍是 WSL 1 | 用 `wsl --list --verbose` 核对。新机可按提示安装 Ubuntu，已有发行版请先备份再转换，详见 [WSL 命令](https://learn.microsoft.com/windows/wsl/basic-commands) |
| 找不到 Linux Docker CLI 或未检测到 `/var/run/docker.sock` | 在 [Docker Desktop](https://docs.docker.com/desktop/features/wsl/) 启用 WSL 2 引擎和 Linux 容器，在 Settings → Resources → WSL Integration 勾选管理器中的同名发行版并应用设置。Docker VMM 仅提供命令行互操作，缺少本项目所需的 WSL Socket |
| 已有 Socket 但连接失败 | 确认引擎已运行、未暂停。可在所选发行版中执行 `docker -H unix:///var/run/docker.sock version`，应同时出现客户端和服务端版本。权限不足请检查用户授权，避免将 Socket 开放给所有人 |
| 0.2.1 提示「发行镜像标签冲突」 | 保留 Docker 镜像和原发行版，使用同一渠道的 0.2.2 或更新完整包点击「启动」。可复用已导入的同一镜像。如仍报冲突，请保留本机 ID 与发行包允许的 ID 以供核对，不要清空 Docker 数据 |

Windows 也可用 `--preflight Ubuntu 检查文件路径` 导出 UTF-8 检查结果。原生 Linux 运行 `./reproagent preflight`。检查不会迁移数据库或导入镜像。工具搜索路径只在当前程序内补充，不修改用户的 shell、WSL 全局设置或 Docker 配置。「诊断」会进一步核对发行包与各镜像。首次安装前缺少的镜像显示为待自动导入，已存在的镜像显示该主机实际使用的 ID。

安装时自动检测 Windows 当前用户的系统代理和 WSL 网络模式。模型列表、连接测试、研究和执行在创建连接客户端时按目标地址重新读取系统规则，包括直连例外。WSL 无法直达 Windows 本机代理时，程序自动转发模型连接。工作台优先使用 WSL 自带的 localhost 转发，连接被拒绝时由托盘管理器转发本机端口，此时请保留托盘进程。无需开启代理的局域网访问或更改 `.wslconfig`。

模型 Base URL 支持局域网或远程 HTTP 服务，如 `http://192.168.1.8:8000/v1`。HTTP 会明文发送 API Key 和模型消息，在不可信网络上请使用 HTTPS。原生 Linux 启动时按端点协议读取 `HTTP_PROXY` 或 `HTTPS_PROXY`，未设置时使用 `ALL_PROXY`，HTTPS 最后可回退到 `HTTP_PROXY`。遵循 `NO_PROXY`，也识别小写变量。更改后执行 `./reproagent restart`。模型使用 HTTP 或 HTTPS 代理，本机回环模型始终直连。代理连接失败时沿用模型连接错误处理，避免绕过系统规则。公开资料、Docker 和实验沙箱沿用原有网络配置。

### 维护与升级

Linux 在解压目录运行以下命令。默认实例位于 `~/.local/share/reproagent-host`。测试时可在子命令前指定 `--home /绝对路径`，目录必须由当前用户独占。Windows 将程序和数据放在所选 Linux 用户目录，Windows 凭据桥和缓存位于 `%LOCALAPPDATA%\ReproAgentHost`，运行和升级期间请保留。不会自动读取或导入开发库、旧端口配置、环境变量中的模型密钥或历史测试目录。

| 命令 | 用途 |
| --- | --- |
| `./reproagent status` | 查询版本、地址、数据路径、进程、凭据与模型状态 |
| `./reproagent doctor` | 检查包、镜像、Docker 资源、当前额度和运行中的 Web/API。修复 Docker 或凭据库问题后再次运行 `up` 或 `restart` |
| `./reproagent logs` | 查看过滤后的近期日志。在共享前再次核对敏感信息 |
| `./reproagent stop`、`./reproagent restart` | 停止接单并等待当前工作结束。超过十分钟会取消等待，避免强行终止实验 |
| `./reproagent replay /已解压的复现包目录` | 使用发行包自带的回放代码、Python 和 Git。仍需 Docker 及原任务记录的镜像和所需依赖。单独执行 ZIP 的 `replay.py` 时还需自行准备 Python 和 Git |
| `./reproagent uninstall` | 停止并移除已安装的发行程序。保留数据、设置、备份、凭据、缓存与 Docker 镜像。使用相同发行包重新运行 `up` 可恢复 |

升级时下载更高版本的完整包并解压到新目录，使用同一系统用户、发行版和实例路径启动。Windows 先退出旧托盘管理器以释放局域网监听。程序会检查签名、磁盘与镜像，保留旧数据并迁移副本。请为新程序、镜像和一份完整数据副本预留空间。切换前检查失败会恢复旧版。若升级中断，重新运行启动入口，程序根据已保存的版本记录继续恢复。新版本允许写入后不会自动用旧数据覆盖新任务。

恢复记录位于 `backups/*/instance.json`，对应的历史数据库和工件保留在 `data/<generation>/`。这些目录共用一块磁盘。做异机备份前先停止服务，另行保护 `private/`、`vault/`、`tls/` 或 Windows 凭据库。密钥丢失时从原备份恢复，不能通过重新生成密钥解密旧凭据。旧版本也无法启动时保留整个实例目录，查看 `logs` 与 `pending.json`，避免手动覆盖活动库。

### 可选的 HTTPS 向导

Windows 点击「多端访问」。Linux 使用 `./reproagent remote enable` 开启本机 HTTPS，或使用 `./reproagent remote enable --lan 192.168.1.20` 选择主机实际持有的私网 IPv4。确认范围，首次设置 12 至 256 字符的实例密码，等待重启。登录者可以管理任务与设置。将公开根证书安全地传到自己的设备，核对 SHA-256 指纹后自行确认信任。不要复制任何私钥。按需允许对应的专用网络防火墙端口。向导不安装系统根证书、不配置公网转发。

Windows 需保留托盘管理器进行局域网转发。关闭管理窗口会收至托盘。点击「关闭局域网」或运行 `./reproagent remote disable` 后，外部连接关闭，本机保留 HTTPS 和密码。地址改变或站点证书到期时，重新运行向导。手动配置域名或反向代理见[远程工作台与客户端](#远程工作台与客户端)。

### 构建和验收完整包

在独立 Linux x86-64 构建机的仓库根目录执行以下命令。`SIGNING_KEY` 指向仓库外权限为 0600 的 32 字节 Ed25519 私钥种子。仅在为新测试渠道首次创建密钥时执行 `(umask 077; set -C; head -c 32 /dev/urandom > "$SIGNING_KEY")`。同一安装渠道升级须保持签名密钥一致。首装时的公钥来自发行包，可信来源和独立校验值仍然必要。

```bash
npm ci --prefix apps/web
npm run build --prefix apps/web
docker pull python:3.12-slim-bookworm
docker build -f backend/Dockerfile.inputs -t reproagent-inputs:1 backend
export UV_PROJECT_ENVIRONMENT="$HOME/.cache/reproagent-package"
uv sync --project backend --managed-python --python 3.12 --locked --no-editable --reinstall-package reproagent
"$UV_PROJECT_ENVIRONMENT/bin/python" deploy/build.py --version 0.2.2 \
  --key "$SIGNING_KEY" --output ReproAgent-linux-x86_64.tar.gz
```

在 Windows x64 的仓库根目录放入上述归档，使用 .NET Framework 4.x 编译器打包。以下 PowerShell 命令的末两行会使用独立测试实例启动本机服务、核对跨进程凭据与 Windows 端 HTTPS，随后停止服务。按需替换发行版名称。

```powershell
$env:UV_PROJECT_ENVIRONMENT = "$env:TEMP\ReproAgent-bridge-build"
uv sync --project backend --managed-python --python 3.12 --locked --no-editable
& "$env:UV_PROJECT_ENVIRONMENT\Scripts\python.exe" deploy/windows/build.py ReproAgent-linux-x86_64.tar.gz ReproAgent-Setup.exe
$test = Start-Process .\ReproAgent-Setup.exe -ArgumentList '--check Ubuntu "%TEMP%\host-check.txt"'.Replace('%TEMP%', $env:TEMP) -WindowStyle Hidden -PassThru -Wait
if ($test.ExitCode -ne 0) { throw "请查看 $env:TEMP\host-check.txt" }
```

两份同密钥、版本递增的发行包分开解压，执行 `python3 deploy/check_release.py /旧版/reproagent/reproagent /新版/reproagent/reproagent`。脚本在临时目录验证并发启动、HTTPS 登录、升级前故障回滚、历史工件保留和卸载重装。执行受控修复验收时，设置 `REPROAGENT_TEST_LAUNCHER` 为解压后启动器的绝对路径，可让 `test_repair_workflow` 额外核对发行包回放结果。

## 本地启动

在第一个终端从仓库根目录启动离线 API。这种方式可在 Windows 上验证持久化、澄清与方案流程，无需模型或 Docker。

```sh
cd backend
uv sync --locked
REPROAGENT_API_MODE=stub uv run --locked uvicorn reproagent.api.main:app --reload --port 8010
```

在第二个终端从仓库根目录启动 Web 工作台。

```sh
cd apps/web
npm ci
npm run dev
```

打开工作台查看 API 连接状态。Vite 开发服务器将 `/api` 请求代理到 `127.0.0.1:8010`。[Web 工作台](http://127.0.0.1:5173) · [FastAPI 接口文档](http://127.0.0.1:8010/docs)

PowerShell 中使用 `$env:REPROAGENT_API_MODE = "stub"`，再运行 uvicorn 命令。双进程（Web + API）可建单并确认目标。加入第三个独立进程 Worker 后，才会消费研究和执行作业。

更新后先备份数据库与工件目录，再同步后端和前端依赖，重启同一版本的 API、Worker 和 Web。若用静态站点，重新执行 `npm run build`，并让站点指向新生成的 `apps/web/dist`。启动时会应用 SQLite 迁移 0015，保留既有任务、澄清轮次和附件，增加运行工件索引、资源峰值与停止原因，以及实例密码、会话和插件回执表。旧分支的资源版和访问版都曾标记为 0014，升级会在事务中核对表和列，只补齐缺少的迁移。若发现残缺或未知结构，迁移会停止，请保留原库并核对备份。澄清任务和实时订阅共享 API 进程内存，开发与部署均使用一个 API 进程。重启会中断未完成的生成，已提交的用户消息和已停止的部分回复可回读。

## 远程工作台与客户端

首版面向单人自托管。主机运行 API、Worker 和 Resource Supervisor，客户端只需连接可达的 HTTPS 站点。局域网和公网使用相同的密码和权限。公网还需要可达的地址、正确的证书和防火墙规则。项目不提供内网穿透。用户可自行接入已有网络服务。

### 从源码手动部署和升级

以下示例从仓库根目录开始，适用于 Linux 或 WSL 的服务账户。先关闭对外入口，停止旧进程，备份数据库及工件。保留已有实例的数据库路径。使用同一个服务账户启动三个进程。

```sh
(cd apps/web && npm ci && npm run build)
export REPROAGENT_WEB_DIST="$PWD/apps/web/dist"
export REPROAGENT_DB_PATH="$PWD/var/reproagent.sqlite3"
export REPROAGENT_PUBLIC_ORIGINS="https://lab.example.org"
cd backend
uv sync --locked
uv run --locked python -m reproagent.access init
```

`init` 仅执行一次。在终端或 SSH 输入 12 至 256 个字符的实例密码。自动部署可用 `--password-file` 读取受保护的 UTF-8 文件。请勿将密码放进命令行参数、仓库或日志。已经有密码时可从设置修改。忘记时在主机上指定同一数据库，执行 `uv run --locked python -m reproagent.access reset`。改密会注销旧会话，任务和模型凭据保留。

`REPROAGENT_PUBLIC_ORIGINS` 用逗号分隔完整的 HTTPS 来源，包含非默认端口，不含路径。例如局域网可用 `https://192.168.1.20:8443`。地址须与客户端输入一致。已设密码但缺少来源，或仅配置来源而没有初始化密码时 API 拒绝启动。两者都未设置时仅支持回环开发。切勿将开发服务器转发到外网。

### 无桌面服务器的模型密钥

已有可用系统密钥库或 Windows 凭据桥接时可以沿用。无桌面主机可选用服务器加密凭据库。下面两项变量须同步给 API 和 Worker，指向互相独立的绝对路径。生产环境建议由部署系统挂载独立密钥文件。下列命令只在首次配置时生成新密钥，已有文件会拒绝覆盖。

```sh
export REPROAGENT_VAULT_DIR="$HOME/.local/share/reproagent/vault"
export REPROAGENT_VAULT_KEY_FILE="$HOME/.config/reproagent/master.key"
(
umask 077
mkdir -p "$(dirname "$REPROAGENT_VAULT_KEY_FILE")"
uv run --locked python -c 'from cryptography.fernet import Fernet; import os; open(os.environ["REPROAGENT_VAULT_KEY_FILE"],"xb").write(Fernet.generate_key())'
)
```

主密钥在 Linux 上须仅允许服务用户访问，单独保管备份。切换凭据库不会自动搬运原有秘密。密钥文件缺失、损坏或权限不符时仍可登录排查，模型调用可能无法继续。优先恢复原主密钥和对应凭据库。无法恢复时创建新库并在工作台重新录入各供应商密钥，再检查旧任务的模型绑定。

### 提供工作台

在 `backend/` 下用不同终端或服务管理器启动以下进程，继承上述环境。真实实验还需准备本文的 Docker 运行环境并在工作台选择两个角色的默认模型。

```sh
uv run --locked uvicorn reproagent.api.main:app --host 127.0.0.1 --port 8010 --proxy-headers --forwarded-allow-ips=127.0.0.1
uv run --locked python -m reproagent.worker --mode real
uv run --locked python -m reproagent.supervisor
```

同机 Caddy 可使用[配置示例](../deploy/Caddyfile)。在仓库根目录运行 `REPROAGENT_SITE=lab.example.org caddy run --config deploy/Caddyfile`。反向代理应保留 Host，覆盖外部传入的转发头、支持分块上传和下载，避免缓存或缓冲 SSE。只开放 HTTPS 入口。局域网可使用设备信任的内部 CA 和匹配证书名称的地址。WSL 需核对从其他设备到代理的系统防火墙及转发。已有证书时也可直接用 Uvicorn 的 `--ssl-certfile`、`--ssl-keyfile`、`--no-proxy-headers` 及实际监听地址替代代理。

连接后先访问 `/api/health`，确认未登录的 `/api/tasks` 返回 401，再登录检查 `/settings/models` 和任务深链接。只验证交互时将 API 改用 `REPROAGENT_API_MODE=stub` 并配套[离线 Worker](#启动离线-worker)。如需停用扩展或澄清时读网页，分别设置 `REPROAGENT_DISABLE_EXTENSION=1`、`REPROAGENT_DISABLE_CLARIFICATION_LINKS=1` 并重启 API。回退时先关闭外部入口，再恢复匹配的服务、数据库和工件备份。

### 安装与使用

- Windows x64 安装 NSIS 包，客户端需要 WebView2。Android ARM64 安装 APK，测试包使用调试签名。两端填入 HTTPS 站点根地址，在服务器登录页输入实例密码。设置页可退出、改密或更换服务器。远程端可以管理全部设置。实验在部署主机执行，客户端不需要 Docker。
- Chrome 打开 `chrome://extensions`，Edge 打开 `edge://extensions`。开启开发者模式，选择“加载已解压的扩展程序”，选中包含 `manifest.json` 的 `apps/extension/` 或解压目录。首次发送需授权访问指定实例。检查当前网址，必要时粘贴回复的永久链接。选区可修改或删除。发送后在任一工作台继续，插件不会打开新标签页。插件凭据与待核对请求只在浏览器会话内保留。结果未知先核对回执，浏览器已重启时先查看工作台。
- 任务发送后由 Agent 决定是否读取明确提供的公开 HTTPS 链接。可在提示词中要求仅记录网址。长摘录最多保留前 12000 个字符，首次澄清对每条消息仅展示开头 4000 个字符。重要要求请放在前面。工作台的显式导入操作仍会请求网页。

### 构建和联测

在 `apps/tauri/` 执行 `npm ci`，安装 Rust、相应平台构建工具和 SDK。Windows 使用 `npm run tauri -- build --bundles nsis --ci`。Android 使用 JDK 17、SDK 36、NDK 和 `aarch64-linux-android` Rust 目标，运行 `npm run tauri -- android build --apk --target aarch64 --debug`。项目已包含 Android 工程，自定义文件选择和下载处理应随源码保留。正式分发需配置自己的签名。Web 构建更新后刷新工作台即可加载，原生变更需要重装或升级客户端。

仓库根目录运行 `node --test tests/extension.test.mjs`。完成后端依赖同步和 Web 构建后，在独立的测试 Python 环境安装 `cryptography`、`playwright` 并运行 `python -m playwright install chromium`。用 `python tests/smoke_clients.py` 或 `python tests/smoke_clients.py msedge` 在临时 HTTPS 实例上验证。`CHROMIUM_EXECUTABLE` 可指向 Chrome for Testing。脚本只给测试副本预授权回环地址，使用临时浏览器配置和仅对本次证书生效的公钥指纹。测试从扩展页面手填链接，验证单次建单、回执核对、窄屏任务刷新、密码轮换和退出。详见[多端验收记录](clients-verification.md)。

## 前端 M0 演示与契约生成

在 `apps/web/` 执行 `npm run dev:mock` 可独立启动 MSW 演示，无需后端。普通 `npm run dev` 使用真实 API。任务 API 已可用，UI-01 至 UI-05 的全流程联调见 [#20](https://github.com/laiduo12345/ReproAgent/issues/20)。生产构建默认使用真实模式。演示模式不得用于业务验收。

在 `/` 对话首页或 `/tasks` 传统表单创建演示任务，都会出现在左侧历史会话与 `/tasks`。首页发起对话后无缝跳转至 `/tasks/:id/chat`，也可以直接打开 `/tasks/demo-flow/chat`，通过顶部紧凑四阶段切换条与目标/方案确认按钮完成全流程。确认资料包后，执行页自动接收演示事件并结束运行。在报告页打开“运行文件”可下载验证报告和复现 ZIP。Mock 任务记录保存在当前页面内存，刷新后重新初始化。

首页示例的提示词和输入文件在 [apps/web/src/examples](../apps/web/src/examples/) 中。点击卡片会把文字和文件一起放入本地草稿，发送时才上传。切换示例会替换上个示例的文件，保留手动添加的附件。若文件重名，原草稿不变。回归时核对配置示例中的 `.env` 以及编码示例中 `orders.csv` 的 UTF-8 BOM。

在两个入口分别用合成文本、公开 URL 或样本文件建单。发送后只提交一次 `POST /api/tasks`，不弹出授权框。任务顶栏的“外发记录”显示演示记录，预置离线任务没有记录。演示模式关闭 MSW 请求日志，不要输入真实敏感信息。

在 `/tasks/demo-4/execution` 检查自动接收、筛选、暂停跟随和复制。打开 `/tasks/demo-8/execution`，切换两次尝试并核对不同补丁。打开 `/tasks/demo-9/execution`，确认失败任务仍能回看日志，报告未发布时可重新查询。打开 `/tasks/waiting-0/execution` 可检查返回研究页的入口。

TanStack Query 管理请求和缓存，Zustand 保存任务列表的搜索和筛选条件。MSW 按 [API 契约](api.md#任务生命周期) 提供任务、两阶段确认、进度、报告、下载和事件端点，覆盖全部任务状态与五种等待原因。演示版草稿生成和执行控制使用 `/api/mock/tasks/:id/advance`。页面布局和组件见 [DESIGN.md](../apps/web/DESIGN.md)。

### 审批联调

在目标卡片中将 Token 上限改为 0，确认后运行一次离线 Worker。打开顶栏“人工审批”，核对已用额度和耗尽项。按 Esc 关闭，刷新后请求应仍待处理。提高 Token 总上限、填写理由并提交，再运行一次 Worker 核对是否进入资料包确认。用两个标签页提交相反决议，只有首次决议生效。沙箱保留时长和费用限额的设置方式不能通过追加预算改变。

方案变更会按请求中的资料包编号、版本和摘要比对可写路径、安装阶段联网主机。换版后须重新确认。恢复请求可重试或放弃，沙箱操作只能在原授权内允许本次或拒绝。过期或失效请求不可提交。浏览器只读取请求和提交决议。在 `apps/web/` 运行 `npm test -- GoalConversation Approvals TaskControls ExecutionWorkspace ResearchWorkspace`。后端复跑见[预算与审批联合验收记录](m2-e2e/part2-budget-approval.md)。

### 查询任务外发记录

在任务顶栏打开“外发记录”，核对[当前告知和累计次数](api.md#外发授权回读)。对话改选后可展开历史授权。重启服务后选择和计数应保留。修改新任务默认值不影响原任务，撤销实际使用的凭据后应提示在当前对话重选。离线任务显示无记录。

### UI-06 资源与模型

在 `/settings` 管理实例沙箱和新任务默认配额，进入 `/settings/models` 统一管理供应商、模型、凭据及两个 Agent 的默认值。远程管理需要登录实例。使用合成数据和回环服务，勿将凭据写入 URL。核对[浏览器及 Docker 验收记录](m2-e2e/part1-settings-consent.md)时关闭 MSW。

`npm run dev:mock` 用于演示交互。沙箱指令约 1.2 秒后模拟回写，过期示例保留 30 秒。模型目录与任务改选仅保存在内存，禁用真实密钥输入。

在 `apps/web/` 运行 `npm test -- GoalConversation RunActions SandboxPanel ModelPanel BudgetPanel SettingsWorkspace handlers`。普通模式与演示模式的凭据处理分别由 `ModelPanel.live.test.tsx` 和 `ModelPanel.test.tsx` 回归。

### 默认配额联调

在普通模式 `/settings` 中编辑[新任务默认配额](api.md#新任务默认配额)。建空任务 A，保存新配置并重启 API，创建 B 后再给两份任务首次建卡。核对 A 保持原值，B 使用新值。保存成功仅显示「已保存」。在两个页面用同一修订号保存，后提交的页面应提示重新读取。费用留空与输入零应分别回读为未设上限和零。

在研究对话或完整方案页勾选候选，点“调整”后修改 CPU、内存或磁盘。编辑时无法提交确认。点“恢复初始值”将表单填回任务创建时的额度，点“取消”放弃编辑。点“应用到本任务”后核对候选勾选、方案版本和另一窗口的旧确认冲突。仅重验须保持原环境。运行期间可在本地沙箱查看采样值，运行结束后在报告中核对额度与峰值。

在 `backend/` 下执行以下命令。第二条需要 Linux 或 WSL 2 和已准备的本地 Docker 测试镜像。

```bash
uv run --locked python -m unittest discover -s tests -p test_resource_limits.py
REPROAGENT_DOCKER_TESTS=1 PYTHONPATH=tests uv run --locked python -m unittest test_sandbox_quota test_docker_sandbox_provider test_repair_workflow
```

### 本地沙箱联调

在 `/settings` 核对[默认列表](images/sandbox-default.png)。已销毁的沙箱默认隐藏，已停止和已过期的沙箱仍可见。每页默认 5 条，可选 10 条或 20 条。勾选「显示已销毁」后可翻页查看[历史记录](images/sandbox-history.png)。切换筛选或每页条数后应回到第一页。[窄屏翻页](images/sandbox-mobile.png)后首条记录应可见。默认视图下，末页记录全部销毁后应退回上一页。

普通模式和 MSW 共用[沙箱接口](api.md#本地沙箱)。在 Linux 或 WSL 2 启动共用 SQLite 的 API、Worker 和独立 Supervisor。首次启动应用迁移 7，请同步更新三个进程。打开 `/settings`，在专用测试任务上分别核对默认销毁、停止保留再释放和到期回收。核对待办期间的操作锁定、停止后固定的运行时长，以及 `sandbox_cleanups` 与实际容器状态。作业租约有效时，Dashboard 可能仍为后续容器预留名额。

在 `backend/` 使用可用的 Docker 环境运行 `REPROAGENT_DOCKER_TESTS=1 uv run --locked python -m unittest discover -s tests -p test_supervisor.py -v`。测试使用临时数据库、独立 Supervisor 和专用容器，通过 HTTP 接口检查采样、保留、销毁与审计。任务取消和强杀恢复用例启动独立的 API、Worker 和 Supervisor，让并发的任务写入和事件读取贯穿取消或重启过程。输出记录 HTTP 操作数和回收耗时，并核对 WAL 完整性与原 Run 的预算记录。

### 模型设置联调

网页以 API 所在系统的凭据库保存 Key。Linux 支持 Secret Service 和 KWallet。安全凭据库不可用时，页面提示原因并禁用新密钥输入。仍可使用匿名端点或通过环境变量提供密钥。

WSL 可以显式使用同一 Windows 账户的凭据管理器。先在 Windows PowerShell 的仓库根目录准备专用环境，避免覆盖 WSL 的 `backend/.venv`。

```powershell
$env:UV_PROJECT_ENVIRONMENT = Join-Path $env:LOCALAPPDATA 'ReproAgent\vault-python'
uv sync --locked --project backend --python 3.12
wsl.exe -d Ubuntu --exec wslpath -u (Join-Path $env:UV_PROJECT_ENVIRONMENT 'Scripts\python.exe')
```

在 Ubuntu 中把输出的绝对路径赋给 `REPROAGENT_WINDOWS_VAULT_PYTHON` 并 export，在 API 和 Worker 进程使用同一值。Windows 环境与 WSL 使用同版项目。WSL 需能运行 Windows 程序。此选项指定了接收密钥的 Windows 解释器，仅使用自己管理的可信环境。凭据通过子进程管道传递，命令行和数据库中不包含密钥。配置后若 Windows 互操作失败，请检查启动会话与路径。切换凭据库不会自动迁移已存的 Key。

在模型配置页核对凭据库名称。该名称只说明检测到的后端，不能证明读写权限。可在测试数据库用合成密钥保存一个回环供应商，刷新后测试连接，核对另一进程也能读取，再删除测试供应商。

从“资源与模型”进入“模型配置”。添加两个 OpenAI 兼容回环服务，先保存连接，获取列表或手动添加模型，再保存两个默认值。核对[接口契约](api.md#模型配置和单次探测)。保存不联网。点击“获取列表”直接读取一次 `/models`，点击“测试连接”直接发送一次 `ping`，后者可能产生费用。两项操作都不弹出授权框，也不使用任务额度。更改地址或路径需重新配置密钥。离线 API 可预填配置，禁用外发探测。

在首页输入框底栏选一个模型并建单，生成期间再改选一次。当前回复及其重试应保持原模型，下一轮开始使用新模型。展开同一菜单可以单独更换另一角色。检查刷新、授权历史、请求总数和账单明细，确认其他任务不变。后端在 `backend/` 运行 `uv run --locked python -m unittest discover -s tests -p test_catalog.py` 和 `uv run --locked python -m unittest discover -s tests -p test_real_runtime.py`。

替换密钥需要 API 和 Worker 在同一账户下访问同一系统凭据库（Windows 凭据管理器、macOS 钥匙串或 Linux Secret Service / KWallet）。无可用后端时拒绝写入，不降级到明文文件。在无桌面 WSL 中可沿用完全匹配的宿主环境凭据或选择无密钥本地服务。不要把管理 API 暴露给不可信网络。CI 使用模拟凭据库和本地接收端。

### 历史操作联调

在 `backend/` 执行 `uv run --locked python -m unittest discover -s tests -p test_run_actions.py`。离线 Worker 完成一次运行后，在报告页展开“运行操作”，选择“重跑此版本”，直接按原判据和执行权限创建新 Run，沿用任务剩余额度。若回执丢失，在原报告上重试，核对只生成一个新 Run。再从原报告的“运行操作”中选择“克隆任务”，确认对话页显示来源和附件清单，新目标从 v1 开始，待确认并使用当前默认预算。新任务按当前默认模型记录外发范围。两个候选的报告、ZIP 和原记录回读见[多候选、重跑与克隆验收记录](m2-e2e/part2-multicandidate-run-history.md)。

### 契约生成

从 `apps/web/` 运行以下命令，经后端离线导出任务生命周期与健康检查契约，再从快照生成 TypeScript。提交时一起更新 `openapi.json` 和 `src/api/generated.ts`。

```sh
npm run api:snapshot
npm run api:generate
```

离线导出需要在 `backend/` 运行过 `uv sync --locked`。联调时也可用 `npm run api:generate:live` 从本地 API 的 `/openapi.json` 生成类型，提交前再运行上述命令同步快照和类型。

Mock 与真实 API 使用相同的 `TaskEvent` 数据结构。事件流按 `after_seq` 补拉，浏览器自动重连使用 `Last-Event-ID`。终态由本次运行的 `task.status_changed` 事件标识。

## 验证

对话、研究和有运行编号的执行页共用任务级历史与 SSE。首页建单前不订阅。历史首页读 50 条，之后按 `next_cursor` 每页读至多 100 条。活动任务在首屏后从已接收的任务序号订阅，首次读取失败可从 0 回放。刷新后重新分页恢复，自动重连使用 `Last-Event-ID`，手动重连使用 `after_seq`。记录按 `event_id` 去重、`seq` 排序，允许跨任务跳号。正常连接和同步完成后不显示状态，断线、重连、补齐和加载失败时显示提示与可用的重试操作。切换任务关闭旧连接并取消分页。

研究页和对话页按 `job_id` 分组，用轮次和中文操作名展示工具审计、来源和降级摘要。缺少作业编号的记录归入早期研究记录。一个作业内的 `round` 记录补充检索轮次，`feedback_summary` 只提供新增、保留、排除数量。`research.outcome` 通知重新读取研究结果，`plan.updated` 通知读取当前草稿，按对象编号、版本和摘要核对。发布事件未提供作业编号，不按时间推断旧稿的归属。回放不提交任何命令。见[补研与冻结记录联调](#补研与冻结记录联调)。

执行工作台（UI-04）在 `/tasks/:id/execution` 中按最新运行编号过滤记录。若状态查询先返回结束，继续接收尾部日志和报告事件，必要时回读历史。终端初始显示最近 100 条匹配日志。点击“加载更早的日志”或“展开全部”可暂停跟随并浏览长记录。复制覆盖已读的全部匹配行。

在 `apps/web/` 运行 `npm test -- src/task-events.test.ts src/ExecutionWorkspace.test.tsx src/GoalConversation.test.tsx src/ResearchWorkspace.test.tsx`，覆盖万行窗口、跨任务切换、分页交叠、断线恢复和版本核对。浏览器验收时，在独立测试库的研究和执行阶段分别中断 SSE，恢复后核对历史中的事件编号及顺序，确认最后一条任务终态已到达。对长日志展开全部，在不同位置检查 `[aria-label="终端日志"] [data-index]` 的节点数，并用唯一内容检查离屏筛选和复制。终端和剪贴板按全部匹配日志连续编号，从 1 开始。

已完成任务从总览和历史侧栏直接进入 `/tasks/:id/report`。执行页收到 `report.ready` 后可打开已发布的报告。报告页刷新时按任务的最新运行编号读取 `ReportResponse`，再校验并解析报告 JSON。文件缺失或校验失败时，保留主裁决、阶段、断言及现有文件摘要，其他下载可以单独重试。

Diff 在报告发布后读取报告 JSON 的 `attempts[].patch` 引用，再从任务工件接口获取实际内容；可选择不同方案执行的补丁。当前 API 不提供运行中的差异快照，没有补丁时显示空态。报告与补丁预览上限均为 2 MiB，读取时核对实际大小与 SHA-256；超限保留原始下载入口。多文件 Unified Diff 的文件头与行号分别展示。运行详情展示资料包版本、状态、阶段及最近更新时间。补丁使用冻结方案标题和尝试序号，校验通过后直接展示内容。可从“管理当前任务”或顶栏“任务控制”暂停、恢复与取消，见[任务控制联调](#任务控制联调)。

报告页（UI-05）按 `attempt_id` 关联逐次验证，按 `candidate_id` 读取对应方案。历史运行使用该次运行的冻结方案与证据。无归档的当前报告在核对基线与任务的冻结资料包引用后，用方案草案的对象编号、版本和目标引用匹配来源。冻结会改变内容摘要。点击“方案与结果”中的不同尝试时，顶部主裁决和整次运行的 ZIP 保持不变。独立验证证据可从“结论与验证”展开，执行日志位于当前尝试的详情底部。回归测试见 `apps/web/src/ReportWorkspace.test.tsx` 与 `ExecutionWorkspace.test.tsx`。

**双入口离线联调。** 按[本地启动](#本地启动)运行普通 Web 和离线 FastAPI。API 与 [Worker](#启动离线-worker) 使用同一隔离数据库。分别从 `/` 对话和 `/tasks` 传统表单新建 pandas CSV 任务，说明实际为 float64，预期为 Int64。每个入口独立完成以下检查。

1. 刷新对话页核对目标，确认目标并进入研究页。运行一次离线 Worker，刷新核对待审方案，勾选并冻结资料包。
2. 在执行页刷新并记录运行编号。再运行一次离线 Worker，观察 SSE 阶段、日志、`report.ready` 和终态。确认刷新及跨页返回后任务、版本和运行记录一致。
3. 记录入口、任务编号、冻结版本、运行编号和 Worker 模式。核对网页与报告 JSON 的主裁决。点击文件大小展开校验信息，下载单工件、报告和 ZIP，核对字节数与 SHA-256。检查离线包中 `manifest.json` 的任务与运行编号，并逐字节比对包内和单独下载的 `report.json`。

离线 Worker 固定返回 `INCONCLUSIVE`，不产出真实补丁。五态、多候选和异常工件使用测试样例覆盖。真实模型、Docker 与干净环境重演由 [#27](https://github.com/laiduo12345/ReproAgent/issues/27) 联合验收。

任务总览（UI-01）在 Mock 和真实 API 模式下均读取 `/api/dashboard/summary` 与 `/api/tasks`。统计不受列表筛选影响；编号/名称搜索与状态筛选交由 API 处理，支持手动刷新及 15 秒轮询。统计和列表分别显示加载/失败状态，可独立重试。窄屏将任务行排为卡片，保留状态和审阅入口。该页面的回归测试位于 `apps/web/src/Dashboard.test.tsx`；任务详情与后续阶段按各自 Issue 继续实现。

首页 `/` 和目标对话页 `/tasks/:id/chat`（UI-02）使用真实 API 完成问题澄清、附件暂存与带文上传（同名取最新版本，合计最多 64 MiB）、真实模式下的公开 GitHub / Stack Overflow URL 导入、目标草稿编辑及目标确认。首页创建任务后无缝跳转至 `/tasks/:id/chat`，保留该地址可在刷新后恢复消息和右侧可折叠目标卡片，并可通过顶部紧凑四阶段切换条查看研究、执行与报告阶段。确认按钮与明确的“确认目标”消息均携带当前审阅版本和任务修订号；遇到 409 冲突重新读取数据，需再次审阅后确认。SSE 更新消息、目标与状态，断线自动重连。

验证流式对话时，在 `backend/` 分别运行 `uv run --locked python -m unittest discover -s tests -p test_task_api.py -v` 和 `uv run --locked python -m unittest discover -s tests -p test_agent_adapters.py -v`。测试使用可暂停的澄清器和本机 HTTP 流，无需付费密钥。

浏览器联调时使用可延迟输出的模型。延迟建单回执，检查首条气泡立即出现在对话页且回执到达时不消失。在回复中途刷新，核对快照续接，输入下一条消息并发送，检查旧回复标记为已停止。保存回执到达前可使用「取消提交」，若输入已经保存，客户端会按编号核对并尝试停止对应轮次。再分别验证停止时保留草稿、上传失败不打断、结构化重试期间正文不重复且不能确认目标。离线 stub 可能在首帧渲染前完成。

使用模拟兼容服务连续返回 503，可观察五次退避并检查停止。第六次请求仍失败后，把服务恢复正常，点击失败回复的「重试」，核对原用户气泡和附件没有重复，输入框草稿仍在。兼容接口按正文或摘要增量重置流式空闲超时，持续正常输出可以超过 60 秒。页面应默认显示最多三行可滚动摘要，模型无摘要或刷新后可回看处理进度。

在目标卡片中选择“编辑”，添加环境、复现步骤和约束。环境值和列表项留空表示未知，移除一行会删除该项。切换到“验证指定方案”须填写核心方法。独立设置验收条件后，再修改预期，核对验收不变。时长以秒填写，费用以美元填写，空白和 0 分别表示未设上限和无额度。保存并刷新后核对版本、事实等级和来源。两处同时编辑时，旧表单需关闭并重新审阅。

已冻结目标只读。审阅方案或补充研究条件时，打开研究页“补充研究”，勾选“需要更改目标、验收条件或指定方法”，提交后返回对话页编辑并确认新版本。此时沿用已授权预算，旧目标和旧方案的确认均不能用于新内容。

离线模式不联网导入讨论，可直接粘贴正文。UI-02 回归测试位于 `apps/web/src/GoalConversation.test.tsx`。真实模式可先输入“目标：修复 CSV 类型；实际：id 被推断为 float64；预期：保留空值并使用 Int64”，拖入或选择 `tests/e2e_cases/case_pandas_csv_dtype/sample.csv` 并导入一个公开讨论 URL，刷新后核对消息、外部链接、事实等级及目标版本，再通过按钮或对话确认。目标卡片省略消息编号，可在目标 API 的 `source_refs` 核对溯源记录。每次上传一个文件。切换任务时会清空未发送的文字和 URL，首次上传或导入失败后可在当前任务重试。研究作业由独立 Worker 消费，启动方式见下文。

研究与方案审阅页（UI-03，`/tasks/:id/research`）在研究期间每 3 秒读取任务状态，待 Worker 发布草稿后加载方案并核对目标版本。通过候选方案查看外部出处与 Agent 推导，打开实验资料包核对复现步骤、Oracle 文件与断言、执行范围、环境和预算。提交时按草稿顺序传入所有勾选的候选编号、完整草稿版本引用和任务修订号。409 冲突会触发重新读取并清空勾选，页面不会自动重试确认。

- Web 连接离线配置的 API 后，确认目标并进入研究页。若尚未启动常驻 Worker，可在 `backend/` 运行 `uv run --locked python -m reproagent.worker --mode stub --once` 处理研究作业。勾选方案并确认，核对任务进入 `EXECUTING` 并产生资料包版本和运行编号。返回研究页并刷新，核对 `GET /research/versions` 的正式资料包、实际勾选与关联运行。草稿和冻结包摘要不同，无法核对正式包时不从草稿推断选择。
- 在 Mock 模式下打开 `/tasks/waiting-0/research`，从方案跳到证据再返回，切换屏幕宽度并核对多选结果。无候选时禁止确认。草稿缺失、任务失败和请求错误分别展示，单凭 404 无法确定失败原因。回归测试见 `apps/web/src/ResearchWorkspace.test.tsx`。

- 前端在 `apps/web/` 运行 `npm run build`，执行 TypeScript 检查和生产构建。
- 前端 Mock 契约验证在 `apps/web/` 运行 `npm test`。浏览器检查首页对话、表单建单、任务确认、日志分页与过滤、报告下载，以及桌面和窄屏布局。
- 后端启动后调用健康检查，并按 API 契约核对响应。[健康检查](http://127.0.0.1:8010/api/health) · [API 契约](api.md)
- 在 `backend/` 运行 `uv run --locked python -m unittest discover -s tests`，验证领域模型序列化和哈希校验。
- 在 `backend/` 运行 `uv run --locked python -m unittest discover -s tests -p test_agent_loop.py`，用受控模型响应和实际 FastMCP 服务验证研究及执行角色的多轮工具调用。将文件名换成 `test_agent_adapters.py`、`test_budget_ledger.py` 和 `test_worker.py` 可分别检查流式分片、预算结算、租约与 SSE 进展。这些测试无需外部模型密钥。
- 在 `backend/` 运行 `uv run --locked python -m unittest discover -s tests -p test_research_agent.py`，离线验证关键词生成、来源降级、引用修复和 Oracle 草案校验。用 `test_public_search.py` 验证公开网页抓取、地址校验、响应限额和分页缓存。用 `test_feedback_research.py` 替换文件名可验证补研的预算限制、多轮查询、证据引用和候选变更。

本地实验数据、数据库和运行日志统一放在仓库根目录的 `var/`，该目录由 Git 忽略。

## 初始化或升级 SQLite

在 `backend/` 执行迁移命令。首次执行会创建仓库根目录下的 `var/reproagent.sqlite3`，重复执行会应用尚未安装的迁移并保留已有数据。API、Worker 和 Resource Supervisor 启动时也会自动应用迁移。导出 OpenAPI 不打开数据库。

```sh
uv run --locked python -m reproagent.infrastructure.storage migrate
```

可加 `--db-path <文件路径>` 初始化独立数据库。相对的自定义路径从当前目录解析。SQLite 需支持严格类型表和 JSON 函数，本地验收使用 uv 管理的 CPython 3.12。API、Worker 和 Resource Supervisor 接入存储时，从 `reproagent.infrastructure.storage` 导入 `connect` 打开已初始化的数据库，操作完成后关闭连接。多语句写入使用显式 SQL 事务。

SQLite 离线验收使用临时目录。可在 `backend/` 运行 `uv run --locked python -m unittest discover -s tests -p test_sqlite_storage.py`，验证初始化、从 v1 升级及保留已有数据。运行 `uv run --locked python -m unittest discover -s tests -p test_task_orchestration.py`，验证两阶段确认、并发修订冲突和入队失败回滚。

## 启动离线 Worker

在独立终端从仓库根目录启动 Worker。

```sh
cd backend
uv run --locked python -m reproagent.worker --mode stub
```

Worker 启动时会应用 SQLite 迁移，默认与控制平面使用仓库的 `var/reproagent.sqlite3`。在 API 和 Worker 的终端中设置相同的 `REPROAGENT_DB_PATH` 可使用隔离数据库。Worker 的 `--db-path` 参数优先于环境变量。工件写入数据库同目录的 `artifacts/`。加 `--once` 可消费至多一个作业后退出，否则 Worker 持续轮询队列。使用 Ctrl+C 停止。

目标确认后，Worker 消费研究作业并发布待确认方案。方案确认后，Worker 依次运行模拟基线、候选执行、验证与报告打包。Stub 模式无需模型、网络或 Docker，报告裁决为 `INCONCLUSIVE`。在 `backend/` 运行 `uv run --locked python -m unittest discover -s tests -p test_worker.py -v` 可验证两阶段确认、SQLite 租约与独立 Worker 进程的完整流程。验证真实 API 与 SSE 时，在 `backend/` 运行 `uv run --locked python -m unittest discover -s tests -p test_task_api.py -v`。测试用临时数据库新建任务，发起两次确认，启动独立 Worker，读取报告与下载，并以本地 HTTP 流验证心跳和续传。手动联调可在 [FastAPI 接口文档](http://127.0.0.1:8010/docs) 按 [任务生命周期](api.md#任务生命周期) 提交目标和方案。

## Agent 接入原型

“资源与模型”里的默认配额只在创建任务时复制。全新安装每个任务默认 2 核、4 GiB 内存和 20 GiB 磁盘，默认搜索 100 轮、迭代 300 次、执行与沙箱各 21600 秒、运行记录 2048 MiB、1 亿 Token，费用不设上限。研究循环默认 300 步，单次检索默认 8 条，最多 20 条。模型连接超时 15 秒，流式无进展超时 180 秒，单次总时限 1200 秒。

真实 Worker 遇到可追加预算会保留作业等候当前用户。前端点击“同意”继续，点击“拒绝”停止本次运行。等待期间应保持 Worker 和 Docker 运行。API 的澄清另需保持原服务进程。已停止的旧任务、无授权来源、实际磁盘不足和宿主资源硬上限无法通过追加额度恢复。

API 和 Worker 的真实运行时默认启用，两个进程应使用相同的模型配置、宿主凭据库和 `REPROAGENT_DB_PATH`。新任务默认有 1000 次外发请求额度。需要覆盖默认值时，在两个进程中设置相同的 `REPROAGENT_REQUEST_LIMIT`，取值为 1 至 2147483647。显式留空或超出范围会阻止真实模式启动。在 Linux 或 WSL 2 中运行 Worker，先确认 Docker CLI 可连接 `/var/run/docker.sock`。若要用本地 wheel 安装额外依赖，请设置 `REPROAGENT_WHEELHOUSE` 指向单独的离线 wheel 目录。使用获批的 PyPI 准备模式时可以不配置该目录。

- 所有模型调用使用 OpenAI 兼容的 Chat Completions API。通过环境变量配置时，设置 `REPROAGENT_MODEL_BASE_URL`、`REPROAGENT_MODEL` 和服务需要的 `REPROAGENT_MODEL_API_KEY`。`REPROAGENT_MODEL_BACKEND` 可省略，显式设置时只接受 `openai-compatible`。
- 澄清与研究、执行修复可分别使用 `REPROAGENT_RESEARCH_` 或 `REPROAGENT_EXECUTION_` 前缀加上 `MODEL_BASE_URL`、`MODEL`、`MODEL_API_KEY`。未设置的字段沿用共享配置。共享 API Key 仅用于共享 API 地址，切换地址时为目标角色单独配置密钥。
- 升级后请核对两个角色的默认模型。已失效的连接会从目录中隐藏，系统不会为旧任务自动选择替代模型。
- 目录首次保存前按角色读取旧配置和环境变量，保存后以目录为准。API 和 Worker 共用 SQLite 和同一宿主凭据库。环境变量由宿主管理，变更后需重启并核对账户。任务按轮次解析所选模型，重跑沿用任务选择，克隆读取当前默认值。

在 `backend/` 下可测试宿主机配置的 OpenAI-compatible 模型。先运行第一条命令查看外发说明和对应的 `scope`，再确认是否用第二条命令发送一次测试请求。将 `research` 改为 `execution` 可检查执行模型。测试只发送模型名、固定消息和配置的鉴权信息，使用本地回环服务可离线验证。

```powershell
uv run --locked python -m reproagent.infrastructure.agent.connection_check research
uv run --locked python -m reproagent.infrastructure.agent.connection_check research --consent '复制上一步返回的 scope'
```

输出的 `result` 可区分[模型服务错误](api.md#模型错误)。仅在模型服务明确返回 `model_not_found` 时报告模型不存在。此命令只读取宿主环境变量。目录内模型的诊断在设置页执行。
- API 使用 `REPROAGENT_API_MODE=real`，运行 `uv run --locked uvicorn reproagent.api.main:app --port 8010`。Worker 运行 `uv run --locked python -m reproagent.worker --mode real`。允许启动后再配置模型。创建真实任务前需选齐两个角色。Worker 缺少 Docker CLI、套接字或显式指定的 wheel 目录时直接报错。仍可显式选用离线模式。
- 选择模型并发送消息即可创建真实任务。任务顶栏可查看外发范围、请求上限和已用次数。API 调用方见[任务输入](api.md#任务输入)。离线与真实 Worker 只领取与各自配置匹配的作业。仅当配置与告知范围都能恢复时，旧任务才可继续。升级改变告知范围时，旧记录保留，可新建任务或从报告克隆。
- API 与 Worker 共用持久化的任务额度。模型每回合、URL 导入及文档读取各占一次，社区搜索同时访问 GitHub 和 Stack Overflow，占两次。调用前扣减，失败不退。新任务同一逻辑请求最多额外重试 5 次，每次实际 Token 和费用单独记录。搜索轮次和执行迭代仍受各自预算限制。
- 当额度无法覆盖下一次调用时，任务页会询问是否提高总上限。关闭窗口后可在「人工审批」继续处理。批准后保留已有消耗，当前澄清、研究或执行在原作业中继续。浏览器只会继续尚未访问上游的链接导入。已退出的历史作业会单独说明恢复方式。
- M1 真实冒烟前，核对 [#50](https://github.com/laiduo12345/ReproAgent/issues/50) 的外发记录和 [#47](https://github.com/laiduo12345/ReproAgent/issues/47) 的请求次数保护。用隔离数据库验证目标变化时首条消息不会发往新地址，正常发送时保存匹配的范围标识，额度耗尽时停止出站请求。完整资源设置和四维账本在 M2 验收。

复现包记录基线的镜像摘要，依赖取自该作业冻结的 wheel 目录，宿主目录后续更新不改变打包内容。真实研究使用确认目标时冻结的实验输入。在方案的 Oracle 文件清单中检查文件编号和摘要，确认后基线按 `verification.json` 写入已审阅的字节。确认以来的后续上传不会替换运行输入。

目标卡可以用自己的话描述现象，无需提供异常原文或指定 Docker 镜像。例如上传 [GBK 案例](../tests/e2e_cases/case_encoding_or_config/)的 `cities.csv` 和 `reproduce.py`，说明「读取中文销售记录时解码失败，希望读到北京 12、上海 7，只修改读取逻辑」。pandas 案例上传 `sample.csv` 和 `reproduce.py`，说明「编号列有空值时被读成浮点数，希望保留缺失值和 Int64 类型」。

研究阶段通过只读工具 `inspect_environment` 探测本机至多 16 个官方 Python 标签。推荐准备 `python:3.10-slim-bookworm`、`python:3.11-slim-bookworm` 和 `python:3.12-slim-bookworm`。镜像 ID、解释器路径和真实版本由系统核验。缺失的镜像须在方案中单独授权 `docker.m.daocloud.io` 拉取。用户指定的 Python 版本不能因安装失败而改变。

新方案使用 `execution_scope.experiment` 版本 3。安装 Python 依赖使用[清华 PyPI 镜像](https://mirrors.tuna.tsinghua.edu.cn/help/pypi/)，Bookworm 主仓库使用[清华 Debian 镜像](https://mirrors.tuna.tsinghua.edu.cn/help/debian/)。缓存未命中时只访问已批准的镜像，不自动回退到其他源。旧方案和历史回放保留原授权。项目的 uv 索引与锁文件使用清华源，前端从 `apps/web/.npmrc` 读取 npmmirror 地址。上述设置不更改系统全局配置。

新方案使用 `execution_scope.experiment`。确认前检查固定依赖、可写路径、允许的变量、包源、网络风险和下载限额。研究模型只给出原始依赖和建议。ExecutionAgent 先在容器内使用 `/deps` 虚拟环境准备原始版本，候选从同一原始环境重建。原始附件在控制面保持不变，准备阶段改动输入将被拒绝。每次验证都从锁文件离线安装，独立检查原故障和回归断言。适用范围见[阶段 6 验收](phase-6-acceptance.md)。

- 只允许本地依赖时保持包源为空。可设置 `REPROAGENT_WHEELHOUSE` 指向只含 wheel 的专用目录，总量不超过 1 GiB。在线模式可复用与公开索引 SHA-256 匹配的文件。
- `pypi` 仅支持预编译 wheel。`debian-bookworm` 支持 Bookworm main 的签名索引和二进制包。Agent 可运行 pip 和 apt-get。网络由 Worker 经专用通道代理，容器本身始终没有外部网卡。禁止任意 URL、上传、源码构建及额外凭据。
- 可持久化的范围为受控包文件、允许的配置变量和合规项目补丁。一次性系统改动不进入交付物。若重建材料不全，只发布带有局限说明的证据。旧任务继续使用原来的准备期授权。

回归 OpenCV 澄清时，使用[示例原文](../tests/e2e_cases/case_numpy_opencv_compat/prompt.txt)，上传 [reproduce.py](../tests/e2e_cases/case_numpy_opencv_compat/reproduce.py) 和 [requirements.txt](../tests/e2e_cases/case_numpy_opencv_compat/requirements.txt)。核对流式回复和目标卡片，保留“最好”和“尽量”的语气，追问“这两个版本”具体指什么。此时不应诊断、推荐方案或启动研究。只测澄清时停在这里。

也可在仓库根目录用以下命令单独复测澄清。设置 `SETTINGS_DB` 指向已配置研究模型的本地数据库，确保当前环境能访问相应凭据。脚本只读该库的模型目录，向所选模型发送示例原文和两个附件，可能消耗额度。每次使用新的输出目录。检查 `messages.json` 和 `goal-draft.json`，脚本会检查没有生成确认版本或研究任务。省略 `--clarification-only` 会进入完整验收流程。

```bash
REPROAGENT_API_MODE=real uv run --locked --project backend python tests/e2e_cases/verify_live.py \
  opencv var/clarify-opencv --settings-db "$SETTINGS_DB" --clarification-only
```

完整复现测试另行明确固定 Python 3.11 和 OpenCV 4.9.0.80，再确认目标。原始环境应安装声明的两个版本，候选只能调整 NumPy。缺少 NumPy 导致的提前退出不能作为 OpenCV 导入故障的复现证据。

第二阶段只拟定修复验收和回归判据。第三阶段取得完整触发结果后，Execution 模型用一个计费回合判断现象并选出可复核的故障特征。验证器释放首次运行的容器，在同一镜像和相同输入的新沙箱中独立重跑。核对报告中的 `baseline.trigger`、`baseline.confirm` 两份命令日志和 [故障判断](api.md#故障判断)。通过后所有候选共享同一份基线。修复后验证器执行 `fix` 脚本并重跑原触发步骤，请使用可重复执行的命令。ZIP 重演核对两份日志及其摘要，无需访问模型。离线黄金案例和有预设故障断言的旧方案仍保留 `baseline` 脚本。

OpenAI 兼容研究模型需要支持 Chat Completions 的 `tools` 和 `tool_choice=required`。研究循环默认 300 步，允许审批追加，一次新检索占一轮。默认社区查询访问 GitHub Issues 和 Stack Overflow，分别占一次外发请求。可单独选择来源，用包名查询 PyPI 版本及依赖。新任务按模型逻辑请求、各来源的请求和文档分页计数，瞬态重试单独计量实际用量。分页不占检索轮次，检索和阅读均预留下一次模型调用。按来源、查询、数量和分页参数复用缓存。

可选环境变量 `REPROAGENT_BRAVE_API_KEY` 仅需在 Worker 宿主进程中设置。模型查过优先来源且判断证据不足时，才可单独请求 Brave Search。未配置密钥或调用失败时仍可使用免密钥来源和公开 HTTPS 页面。密钥只发往固定的 Brave 搜索端点。旧任务保持原授权范围，重新选择模型后再使用新增来源。

`fetch_public` 按字符读取正文。`offset` 从 0 开始，`length` 默认及上限均为 6000。传入 `search_term` 时，从指定偏移处开始查找下一个匹配，不区分大小写，未找到返回空摘录。抓取直连已通过公网地址检查的 IP，按原域名校验证书，禁用环境代理和自动重定向。单次请求连同 DNS 解析限时 30 秒，普通网页传输和解压后各限 1 MiB。PyPI 包元数据上限为 8 MiB。

从 `backend/` 运行以下离线检查。模型、公开检索和 Docker 边界使用替身，控制平面、持久化和 Worker 工作流使用项目实际实现。

```sh
uv run --locked python -m unittest discover -s tests -p test_real_runtime.py
uv run --locked python -m unittest discover -s tests -p test_environment_planning.py
uv run --locked python -m unittest discover -s tests -p test_task_api.py
uv run --locked python -m unittest discover -s tests -p test_attempt_artifacts.py
uv run --locked python -m unittest discover -s tests -p test_research_outcomes.py
```

装配联测同时检查研究游标及草稿发布、候选补丁从报告引用下载及与 ZIP 一致、跨任务工件拒绝，以及待补充时保留确认目标而不创建执行作业。真实 HTTP SSE 的断线续传在任务 API 回归中验证。 逐条对账和复跑方法见[事件游标续读验收记录](m2-e2e/part2-event-reconnect.md)。

真实 Worker 验收使用新的 SQLite 路径，并在启动前从运行 Worker 的 Linux 或 WSL 终端执行 `docker -H unix:///var/run/docker.sock info`。API 和 Worker 使用同一模型、请求额度和数据库。授权后提交上文的 pandas 输入，记录任务编号、确认目标的版本及摘要、确认资料包的版本及摘要和运行编号。报告发布后，用报告索引中的编号读取报告和候选补丁，比对工件 SHA-256、ZIP 内的样本和补丁，保留 `VERIFIED_CONDITIONAL` 正例及故障输出不匹配的对照报告。把这些运行记录与 SSE 游标、代码版本和脱敏报告摘要一并交给 [#27](https://github.com/laiduo12345/ReproAgent/issues/27)。离线联测的裁决只用于回归。

在 `backend/` 安装锁定依赖后，可以运行以下离线单测。

```sh
uv run --locked python -m unittest discover -s tests -p test_agent_adapters.py -v
```

执行代理需要支持 Chat Completions 工具调用的 API，才能在修复容器内自主读写和自测。以下命令会发送一次真实模型请求，可能产生费用。在宿主机配置 `REPROAGENT_MODEL_BASE_URL`（包含供应商要求的路径前缀，例如 `/v1`）、`REPROAGENT_MODEL` 和可选的 `REPROAGENT_MODEL_API_KEY`。远程服务使用 HTTPS。

```sh
uv run --locked python -c "import asyncio, os; from reproagent.infrastructure.agent.adapters import ModelAgentBackend; from reproagent.infrastructure.agent.openai_compatible import OpenAICompatibleModel; model = OpenAICompatibleModel(base_url=os.environ['REPROAGENT_MODEL_BASE_URL'], model=os.environ['REPROAGENT_MODEL'], api_key=os.getenv('REPROAGENT_MODEL_API_KEY')); print(asyncio.run(ModelAgentBackend(model).run('Reply only with REPROAGENT_OK.')).text)"
```

文本请求通过 `run(prompt)` 发送。模型可以通过 `complete(messages, tools=...)` 返回待处理的函数调用，由调用方决定是否执行。凭据由宿主机控制平面持有，调用方不得将凭据写入提示词、工件或 Docker 容器配置。

### 自主修复验收

在 Linux 或 WSL 2 的 `backend/` 目录运行。需要本机 Docker Engine、Git 和已缓存的 `docker.io/library/python:3.12-slim-bookworm`。模型响应由测试脚本提供，无需 API 密钥。

```sh
PYTHONPATH=tests REPROAGENT_DOCKER_TESTS=1 uv run --locked python -m unittest -v \
  test_docker_sandbox_provider.DockerSandboxTests.test_repair_clone_isolates_children_and_seals_only_checked_changes \
  test_repair_workflow
```

第一项检查命令和子进程的读写权限、只读样本、受保护目录、后台进程清理和快照一致性。第二项用 CSV 大整数精度案例完成四次决策，覆盖诊断、失败后修正、额外自测失败时主动提交、独立验证和 ZIP 回放。两次裁决应均为 `VERIFIED_CONDITIONAL`。

调试命令以 UID 10002 运行，使用 `/tmp` 存放临时文件。写入现有授权文件可用 `python -c` 等普通命令。创建和删除工作区文件需走文件工具或 Git 补丁。单次命令默认 60 秒，Shell 默认 120 秒，最多 1200 秒，受总时限与沙箱 TTL 约束。标准输出与错误流合计超过 8 MiB 时停止命令和容器。完整日志及提交说明通过报告中的候选工件引用读取。

## Docker 沙箱 PoC

在 Linux 或 WSL 2 中使用 Docker CLI 和本地 Docker Engine。Docker 须支持 cgroup v2 的 CPU、内存、swap 和 PID 限额，并启用默认 seccomp。补丁重演测试需要 Git。

WSL 2 使用 Docker Desktop 时，守护进程的数据盘与工作发行版的磁盘分开检查。默认数据根目录 `/var/lib/docker` 对应的可用空间可用 `wsl.exe --distribution docker-desktop --cd / --exec stat -f -c '%a %S' /mnt/docker-desktop-disk/data/docker` 核对（可用块数乘以块大小）。若 WSL 互操作不可用、数据盘布局不匹配或空间不足，预检会拒绝启动实验。原生 Linux 直接检查引擎报告的数据根目录。

用 `docker -H unix:///var/run/docker.sock info` 确认可访问本地服务后，从 `backend/` 运行以下命令。

```sh
uv run --locked python -m reproagent.infrastructure.sandbox.poc --pull
REPROAGENT_DOCKER_TESTS=1 uv run --locked python -m unittest discover -s tests -p test_sandbox_poc.py -v
```

首次运行用 `--pull` 拉取官方 Python 镜像，已有镜像时可省略。实验容器全程断网。运行结果与清理状态保存在 `var/sandbox-poc/<run_id>/result.json`，通过运行检查后会在同目录导出 `changes.patch`。

## 启动 Resource Supervisor

在 Linux 或 WSL 2 的独立终端进入 `backend/`，使用与 Worker 相同的 SQLite 数据库和本地 Docker Engine。默认数据库为仓库根目录的 `var/reproagent.sqlite3`。`--db-path` 优先于环境变量 `REPROAGENT_DB_PATH`。

```sh
uv run --locked python -m reproagent.supervisor
```

进程每 0.5 秒扫描待办，最多并发清理四个沙箱。普通清理最多占用三个名额，为失联、超时及孤儿容器保留一个名额。若有取消、手动停止或释放等普通请求等待且尚无普通清理在执行，下一批会为它们分配一个可用名额。清理失败后保留请求，紧急程度不变时跳过一轮再重试。

收到 Ctrl+C 或 SIGTERM 后等待已派发的清理完成。加 `--once` 可只扫描一轮，有处置失败时返回非零退出码。Worker 默认租约 9 秒，每 2 秒续租一次。命令截止时间独立记录，即使心跳持续续租也会回收超时容器。

取消发生在 Docker 创建过程中时，首次查无容器会记录 `awaiting_create`，并在 30 秒创建窗口内按名称复查。超过窗口后仍会按标签和名称核对没有容器 ID 的销毁记录。若原清理进程退出，Supervisor 在清理令牌过期后接管。找到容器并核验归属后，先记录不可变 ID，再按该 ID 清理和复查。已确认删除且有 ID 的记录不再触发迟到容器扫描。

Worker 轮询时检查租约已过期的作业，等待 Supervisor 销毁关联沙箱，再按原 `operation_id` 和检查点摘要决定是否恢复。已保存的最终结果只补做发布，发布前校验工件的字节摘要。结果缺失或校验失败时进入 `WAITING_USER(recovery_uncertain)`，审批说明包含原作业和操作编号。API 和 Worker 启动时清理超过一分钟的本版本工件临时项，清理前先取得写入进程使用的文件锁。

手动停止、释放和取消使用[契约 D](work-division-and-contracts.md#契约-d执行调度验证与带外守护part-2--part-4)中的控制字段。可查询 `sandbox_cleanups` 的 `reason`、`outcome`、`recorded_at` 和归属字段排查回收过程。已关联运行的操作会追加 `log` 系统事件。遇到 `retry`，检查 Docker Engine 是否可用以及容器 ID 和归属标签是否匹配。

离线测试和真实 Docker 验收均使用临时数据库。在 [Docker 沙箱运行时](#docker-沙箱运行时)所述环境准备好 Python 3.12 镜像后，从 `backend/` 运行以下命令。

```sh
uv run --locked python -m unittest discover -s tests -p test_supervisor.py -v
REPROAGENT_DOCKER_TESTS=1 uv run --locked python -m unittest discover -s tests -p test_supervisor.py -v
```

真实用例启动独立 Supervisor，验证默认取消、手动停止和保留、释放、TTL 到期与重复扫描。故障用例用 Worker 的真实作业领取和续租流程运行固定长命令。分别向测试 Worker 发送 SIGKILL、阻塞事件循环并保持续租，核对 Docker 实际状态和审计行，打印实测回收时间。强杀后回收超过 15 秒时测试失败。

在 Ubuntu 22.04（WSL 2、Python 3.12.13、Docker Engine 29.1.3）验收时，从发送 SIGKILL 到确认容器销毁耗时 8.573 秒。设置 4 秒单步时限且保持心跳时，从收到命令就绪信号到确认销毁耗时 4.059 秒。两类用例均核实对应容器已消失。手动停止后 Docker 确认负载停止，后续主动释放和 TTL 到期各有销毁审计，重启并重复扫描未新增清理记录。

## 公开仓库与数据

在仓库根目录用运行 Worker 的 Docker 引擎构建一次材料镜像。Worker 按本机镜像 ID 创建临时容器。每次下载和处理都不挂载宿主目录。回放只需实验所用的镜像与依赖，材料镜像不参与回放。

```bash
docker build -f backend/Dockerfile.inputs -t reproagent-inputs:1 backend
docker run --rm --pull=never --network=none --entrypoint=bash reproagent-inputs:1 -c 'git --version && curl --version && python --version'
```

材料处理优先采用任务的资源配额。没有资源快照时，默认使用 2 核、4 GiB 内存和 20 GiB 磁盘。

`REPROAGENT_INPUT_IMAGE` 可指定已构建的镜像。`REPROAGENT_INPUT_SOURCES` 默认值为 `pypi,debian-bookworm`，用逗号分隔，设为空字符串可禁用处理工具安装。安装阶段支持 Python wheel 和 Debian Bookworm 包，沿用实验代理的镜像源与摘要检查。安装后关闭包代理并重启容器，处理脚本以 UID 10001 运行。对系统工具和运行库的修改随临时容器回收。

公开讨论、检索和材料下载默认直连。需要代理时，在启动 API 和 Worker 前设置 `REPROAGENT_PUBLIC_PROXY`，只接受不带凭据的 HTTP 代理地址。WSL 2 的 NAT 模式下，如果 Windows 代理已允许 WSL 访问，可按实际端口设置，例如

```bash
gateway=$(ip -4 route show default | awk 'NR==1 {print $3}')
export REPROAGENT_PUBLIC_PROXY="http://${gateway}:7890"
```

应用仍会逐跳检查公网地址，向代理发起目标 IP 的 CONNECT 隧道，并用原主机名校验证书。模型连接和实验容器不继承这项设置。停用时执行 `unset REPROAGENT_PUBLIC_PROXY` 并重启服务。

用 Linux 或 WSL 运行下列验收。先准备 `python:3.11-slim-bookworm` 和上面的工具镜像。测试使用固定网络响应、脚本化模型、真实 Docker 与独立回放进程。大容量用例会创建 1 GiB 数据和 8300 个模拟源码文件，请将 `TMPDIR` 指向有足够空间的磁盘，并给 Docker 数据盘留出多份副本空间。

```bash
cd backend
REPROAGENT_INPUT_TESTS=1 uv run --locked python -m unittest discover -s tests -p test_public_inputs.py
TMPDIR="$HOME/.cache" REPROAGENT_LARGE_INPUTS=1 REPROAGENT_INPUT_TESTS=1 uv run --locked python -m unittest discover -s tests -p test_public_inputs.py
```

实际体验时可在新任务中粘贴公开 Issue、仓库或数据直链，写明期望使用的版本与样本。确认目标时会保存用户明确提供的公开网址，包括插件提交的来源网址。网页摘录中的链接不会被视为用户指定的来源。研究阶段按任务外发额度读取指定讨论或回复，保留附件链接。确认目标后在研究对话查看材料操作，勾选候选前检查材料摘要与相对路径。旧任务保留当时的外发授权范围。如果需要新增公开获取权限，在对话中重新选择模型。请勿向任务提交密码、Cookie 或签名下载地址。

## Docker 沙箱运行时

`DockerSandboxProvider` 实现 [SandboxProvider 端口](../backend/src/reproagent/domain/ports.py#L229)。运行需要 Linux 或 WSL 2、Python 3.12+、Git，以及可访问本地 Docker socket 的 Docker Engine。主机体检核对 cgroup v2、默认 seccomp、资源控制、可用 CPU、内存及 Docker 数据目录和实验临时目录的磁盘空间。体检不通过时抛出带具体原因的 `EnvironmentUnsupported`，其裁决值为 `ENVIRONMENT_UNSUPPORTED`。

- 镜像须为 Linux Python 镜像，提供 `python3` 或 `python`，解析出的 Python 3 绝对路径须位于 `/usr/local/bin`、`/usr/bin` 或 `/bin`，且镜像不能声明额外可写卷。若镜像未缓存，控制平面仅在 `setup_network_hosts` 批准相应仓库后拉取。用镜像 ID 创建容器和克隆，容器全程使用 `--network=none`。Docker 守护进程的镜像源及传输端点由宿主机配置管理。Oracle 在验证和 ZIP 重演时以 `OPENBLAS_NUM_THREADS=1` 启动，Oracle 启动的子进程继承这个值，避免数值库的线程池触达容器的 32 个进程和线程上限。
- 旧版方案声明额外依赖时，镜像还须提供 `venv` 和支持 `--python` 的 pip。临时容器通过 `pip download --only-binary=:all:` 解析，下载目录上限 1 GiB。最终选中的文件经 SHA-256 校验后只读挂载至 `/wheels`，用 `pip install --no-index` 装入私有的 `/deps`（1 GiB）。实验可写工作区为 64 MiB tmpfs，快照保留常规文件和目录及文件可执行位。快照由同一 Provider 持有，完成使用后可调用 `release_snapshot`，退出 Provider 的异步上下文时会统一释放。
- 在首条命令前调用 `mount_readonly(sandbox_id, path, artifact)`。Provider 从 `ArtifactStore` 核验文件摘要和大小后，将文件呈现在容器内的 `/oracle/<path>`。调用者可使用 `sample_resources` 取得活动容器的 CPU 毫核数和内存字节数。
- 用 `SandboxOwner` 绑定任务与可选的运行、作业和租约持有者后，Provider 会同步生命周期、配额、TTL、单步截止时间和容器引用至 SQLite。退出异步上下文时按策略清理。显式保留且已确认停止的容器由 [Resource Supervisor](#启动-resource-supervisor) 到期回收。

在 `backend/` 中准备验收镜像并执行真实 Docker 测试：

```sh
uv sync --locked
docker -H unix:///var/run/docker.sock pull docker.m.daocloud.io/library/python:3.12-slim-bookworm
docker -H unix:///var/run/docker.sock tag docker.m.daocloud.io/library/python:3.12-slim-bookworm python:3.12-slim-bookworm
REPROAGENT_DOCKER_TESTS=1 uv run --locked python -m unittest discover -s tests -p test_docker_sandbox_provider.py -v
docker -H unix:///var/run/docker.sock ps -a --filter label=io.reproagent.sandbox
```

使用 `python -m unittest discover -s backend/tests -p 'test_runtime_*.py'` 在仓库根目录运行运行时专项测试，覆盖受控 HTTP 响应、44 轮长上下文、工具并发和磁盘记账。按本节的 Docker 验收配置运行 `test_docker_sandbox_provider` 和 `test_repair_workflow`，可检查超时后复用容器、20 MiB 日志隔离、私有归档与 ZIP 回放。

测试检查 Docker 不可用及配额不足的错误、完整生命周期、运行中资源采样、命令输出截断、TTL 和命令超时回收、凭据隔离、离线安装、只读工件，以及独立克隆之间的文件隔离和 Git 补丁重演。真实 Worker 为每个作业建立独立的 Provider 生命周期。命令、沙箱和模型配置见上文。

### 补研与冻结记录联调

在 `backend/` 执行 `uv run --locked python -m unittest discover -s tests -p test_autonomous_research.py`，检查附件切片、流式回复、检索回退、环境和证据校验。模型及搜索响应由测试控制。手动联调时，分别用反馈和执行失败触发草稿修订，在新版审阅页核对旧版来源、变更脚本和断言，确认前检查运行列表没有新增记录。

数据库 v9 将当前方案草稿纳入 `plan_history`，不能还原升级前已被覆盖的草稿。在 `apps/web/` 运行 `npm test -- src/task-events.test.ts src/ResearchWorkspace.test.tsx src/ResearchReviewActions.test.tsx src/mocks/handlers.test.ts`。在 `backend/` 运行 `uv run --locked python -m unittest discover -s tests -p test_research_review.py`。用 `test_feedback_research.py` 复跑[固定材料的两轮检索](m2-e2e/part2-same-goal-feedback.md)，用 `test_research_outcomes.py` 检查追问、无解和降级。

1. 在 Mock 模式打开 `/tasks/waiting-0/research`，用“补充研究”或“针对这项补充”填写要求。后者把方案标题和编号写入可编辑的正文。另勾选希望保留的方案。提交只调用 `POST /research/feedback`，普通消息不会启动研究。点“演示推进”前回看只读旧稿，推进后核对轮次、变化数量和新版空勾选。`/tasks/waiting-4/research` 可演练无稿追问，回传结果的作业编号。Mock 数据仅在当前页面内存中保存。
2. 刷新和双标签页使用同一独立测试库的 Web、API 和 Worker。点“稍后审阅”后从任务列表返回，原稿仍待审，未冻结的选择不保留。让反馈和旧稿确认在两个标签页分别先到，迟到请求应返回 409。若页面已收到事件，旧操作应直接失效。断线后核对进度记录和事件编号，补研前后不重复入队。离线 Worker 默认复用原候选。
3. 只有重新勾选并明确确认才新增 Run。窄屏打开资料包、按 Esc 返回，检查焦点与同版勾选。回读正式包的选择、判据、权限和运行链接。预算耗尽时从顶栏审批，追加后继续原反馈。修改冻结目标、验收或指定方法需到对话页重新确认，见[目标换版验收记录](m2-e2e/part2-goal-reapproval.md)。真实检索和跨模块账单证据归 [#62](https://github.com/laiduo12345/ReproAgent/issues/62)。

### 任务控制联调

在 `backend/` 执行 `uv run --locked python -m unittest discover -s tests -p test_task_controls.py`。用离线 Worker 验证排队、结果发布前暂停、重启后恢复、工件缺失与租约撤销。用模拟的 Supervisor 回写分别验证保留、释放及停止请求竞争。真实容器的生命周期另见 Supervisor 验收。

手动联调时，先停止 Worker，确认目标后在任务顶栏打开“任务控制”并暂停。重启 Worker 应保持暂停，恢复后仅生成一份研究结果。运行中的暂停只在调度或阶段发布边界生效。取消时同时运行 Supervisor，按任务和沙箱状态核对保留策略和原定到期时间。即使 Run 已撤销，任务仍应保持 `CANCELLING`，直至进程和沙箱停止得到确认。默认销毁沙箱，选择保留只允许符合条件的已停止容器保留至原到期时间。强杀后的恢复路径见[安全与韧性对抗验收](#安全与韧性对抗验收)。

### 安全与韧性对抗验收

在符合 [Docker 沙箱运行时](#docker-沙箱运行时)要求的 Linux 或 WSL 2 上，从仓库根目录执行[联测脚本](../tests/e2e_cases/verify_resilience.py)。测试使用临时数据库和独立容器，只向测试启动的 Worker 发送 SIGKILL。标准输出保留验收证据，诊断信息写入标准错误。未启用 Docker、跳过用例或断言失败时命令以非零状态退出。

```sh
docker image inspect python:3.11-slim-bookworm >/dev/null 2>&1 || (
  docker pull docker.m.daocloud.io/library/python:3.11-slim-bookworm &&
  docker tag docker.m.daocloud.io/library/python:3.11-slim-bookworm python:3.11-slim-bookworm
)
docker image inspect python:3.12-slim-bookworm >/dev/null 2>&1 || (
  docker pull docker.m.daocloud.io/library/python:3.12-slim-bookworm &&
  docker tag docker.m.daocloud.io/library/python:3.12-slim-bookworm python:3.12-slim-bookworm
)
mkdir -p var
PYTHONPATH=backend/tests REPROAGENT_DOCKER_TESTS=1 uv run --locked --project backend \
  python -u tests/e2e_cases/verify_resilience.py > var/resilience.log
```

| 场景 | 核对内容 |
| --- | --- |
| 只读判据 | 用 GBK 案例复现原始故障。尝试覆盖或删除判据均收到 `EROFS`。硬编码示例输出无法通过第二份输入的 `sales_amounts`，裁决均为 `REPRODUCED_UNRESOLVED`。正常补丁通过全部三项断言。临时工件被等长改写后，摘要复核给出 `INCONCLUSIVE`。 |
| 网关与容器 | 按 Run 核对受保护测试写入及补丁、越界读写、禁用命令共 6 条拒绝审计。另行核对 Provider 拒绝越界读写、容器拒绝身份变更及外连路由。使用文档保留地址检查 UDP 路由，不发送数据。 |
| 资源限额 | 在 250 毫核、96 MiB、无交换空间的独立容器内，检查短时负载使 `nr_throttled` 增长。一次 97 MiB 分配触发进程退出码 137，`oom_kill` 增加 1。 |
| 执行中强杀 | 从 SIGKILL 计时至 Supervisor 记录销毁且 Docker 确认容器消失，须小于 15 秒。重启 Worker 后，缺失发布断点的任务进入 `WAITING_USER(recovery_uncertain)`。核对原 Run、作业、操作编号及预算记录，无重复执行或错误报告。 |
| 发布断点 | 使用离线 Worker 在发布前强杀，完整断点只续发一次报告，原 Run 和扣费记录不变。工件受损时暂停并等待用户决定。 |

2026-12-15 在 WSL 2 Ubuntu 22.04、Python 3.12.13、Docker Engine 29.1.3 下实测，[8 项均通过且无跳过](m2-e2e/resilience.log)。三种篡改场景均未获通过。CPU 限流计数增加 50，超限进程被终止一次。强杀 Worker 后 8.760 秒确认容器已销毁，重启后原任务等待恢复决策。

### 单机配额与多候选验收

API 启动时读取 `REPROAGENT_SANDBOX_CAPACITY`（正整数，默认 1）。同一主机的 API 和所有 Worker 应使用同一个 SQLite 文件。单个 Worker 串行执行，启动多个 Worker 时共享该上限。即使只有一个作业，真实 Worker 也会检查机器当前可用内存。主机和 Docker Engine 的 CPU、总内存上限分别取较小值。临时资源不足时执行作业保持 `QUEUED`，资源恢复后重新尝试。单个方案超过机器硬上限时，空闲 Worker 交由 Docker 体检给出明确原因。Worker 日志按作业编号区分排队时间 `queue_wait_ms`、镜像拉取时间 `download_ms` 和依赖准备时间 `setup_ms`。

真实 Worker 默认将离线 wheel 的安装结果缓存在数据库同级的 `sandbox-cache/`。用 `REPROAGENT_SANDBOX_CACHE_DIR` 指定 Worker 独占的本地目录，设为空字符串可关闭。直接构造 Provider 时传入 `cache_dir` 才开启。缓存键包含镜像 ID、解释器绝对路径和 Python 版本、依赖要求及每个冻结 wheel 的文件名和 SHA-256。安装成功后、装入工作区前，用镜像内的 `tar` 流式导出 `/deps`，单条最多 224 MiB，保留最近写入的 4 条。命中后核验摘要，在新容器的私有 tmpfs 内解包。缓存目录不会挂进容器。镜像缺少 `tar` 时仍可从离线 wheel 安装。

按 [pandas 黄金案例](#pandas-csv-int64-黄金案例)的锁文件准备 CPython 3.11 的 Linux wheel，在仓库根目录执行下列命令。`--output` 使用尚未创建的目录。

```sh
uv run --locked --project backend python tests/e2e_cases/case_pandas_csv_dtype/verify_isolation.py \
  --wheelhouse /absolute/path/to/wheels --output var/pandas-isolation
```

[验收脚本](../tests/e2e_cases/case_pandas_csv_dtype/verify_isolation.py)固定研究方案和模型补丁，走两阶段确认、两个 Worker、执行工具、独立验证和任务下载接口。每次创建沙箱时在同一事务内记录活动数量。两个任务以相反顺序各运行两个候选，检查起始工作区与基线一致、依赖标记互不可见、跨任务读取返回 404、报告与 ZIP 内补丁及原始证据逐字节一致。输出目录保留 `tasks.sqlite3`、`artifacts/`、`setup-ms.json` 和 `evidence.json`。

2026-12-13 在 WSL 2 Ubuntu 22.04、Docker Engine 29.1.3 实测。每个容器限 1 CPU、384 MiB，使用同一份离线 wheel 和本地 `python:3.11-slim-bookworm` 镜像（ID 前缀 `ef56ae98435c`，下载耗时 0 ms）。每组使用新的 Provider，从创建前计时至首次列目录返回，包含体检、冻结 wheel、启动和依赖准备。之后另行检查 pandas 可导入。

| 依赖缓存 | 关闭 | 首次写入 | 第二次命中 |
| --- | ---: | ---: | ---: |
| 环境准备耗时 | 12,315 ms | 11,198 ms | 1,454 ms |

本次命中比关闭缓存少用 88.2%。两个执行作业中第二个排队 21,892 ms，10 个沙箱的并发峰值为 1，最终全部销毁。下表记录两次运行的标识和补丁 SHA-256 前缀。主裁决均来自 `Int64`，ZIP 的 `changes.patch` 对应这一方案。

| 基线 | 顺序 | 候选 | 尝试 | 沙箱 | 补丁摘要 | 裁决 |
| --- | ---: | --- | --- | --- | --- | --- |
| a7d001a6 | 1 | Int64 | cb68d35e | 89eee8ef | 629401fb | VERIFIED_CONDITIONAL |
| a7d001a6 | 2 | Float64 | 627a3d72 | 9e749c44 | abff5fb7 | REPRODUCED_UNRESOLVED |
| db228007 | 1 | Float64 | b0860165 | 655da14a | abff5fb7 | REPRODUCED_UNRESOLVED |
| db228007 | 2 | Int64 | 17147a28 | 0abd620f | 629401fb | VERIFIED_CONDITIONAL |

## M2 依赖兼容与编码黄金案例

[独立验收脚本](../tests/e2e_cases/verify_golden.py)使用真实 Docker、已确认的固定方案和只读 Oracle。每个案例从原始输入独立运行两轮。两轮都要先匹配故障签名并通过基线断言，再对每个候选单独克隆、应用补丁，在新容器中复验。

| 案例 | 原始故障 | 候选及预期裁决 |
| --- | --- | --- |
| [NumPy 与 OpenCV](../tests/e2e_cases/case_numpy_opencv_compat/case.json) | NumPy 2.1.0 与 opencv-python-headless 4.9.0.80 导入失败，出现 `_ARRAY_API not found` 和 `numpy.core.multiarray failed to import` | 固定 OpenCV，回退到 NumPy 1.26.4，得到 `VERIFIED_CONDITIONAL`。备选升级 OpenCV 至 4.10.0.84，虽能正确转换灰度像素，却违反固定版本约束，得到 `REPRODUCED_UNRESOLVED`。第二轮交换执行顺序，核对两份补丁的 SHA-256 和各自裁决。 |
| [中文销售记录](../tests/e2e_cases/case_encoding_or_config/case.json) | 将 GBK 文件按 UTF-8 读取，触发 `UnicodeDecodeError` | 补丁只改读取编码。校验城市、金额、另一份输入和原始文件字节，得到 `VERIFIED_CONDITIONAL`。 |

在 Linux x86-64 或同架构 WSL 2 上使用 [Docker 沙箱运行时](#docker-沙箱运行时)、Git、uv 和带 pip 的 Python 3。从仓库根目录准备本地镜像。按[锁文件](../tests/e2e_cases/case_numpy_opencv_compat/wheels.lock)逐个下载 CPython 3.11 兼容 wheel。两个候选都从相同基础镜像重建。以下变量须在同一个终端内保留。

```sh
docker image inspect python:3.11-slim-bookworm >/dev/null 2>&1 || (
  docker pull docker.m.daocloud.io/library/python:3.11-slim-bookworm &&
  docker tag docker.m.daocloud.io/library/python:3.11-slim-bookworm python:3.11-slim-bookworm
)
case_dir=tests/e2e_cases/case_numpy_opencv_compat
wheels="$(mktemp -d)"
mkdir -p "$wheels"
while read -r pin digest; do
  printf '%s %s\n' "$pin" "$digest" | python3 -m pip download -i https://pypi.tuna.tsinghua.edu.cn/simple --no-deps --require-hashes \
    --only-binary=:all: --platform manylinux2014_x86_64 --python-version 3.11 \
    --implementation cp --abi cp311 --abi abi3 -d "$wheels" -r /dev/stdin
done < "$case_dir/wheels.lock"
export REPROAGENT_WHEELHOUSE="$wheels"
```

离线测试和 Docker 验收分别使用以下命令。可给验收脚本加 `--case case_encoding_or_config` 单跑编码案例，此时只需本地 Python 基础镜像。每次指定尚未创建的输出目录。

```sh
uv run --locked --project backend python -m unittest discover -s tests/e2e_cases -p test_golden.py -v
uv run --locked --project backend python tests/e2e_cases/verify_golden.py --output var/golden-m2
```

输出目录下每个案例的 `first/` 和 `second/` 各包含 `report.json`、原始工件和 `reproduction.zip`。ZIP 收录各候选的日志和补丁，重演主裁决时需要本地保留相同 ID 的镜像。可按以下方式重演第二轮的优选方案。

```sh
replay_dir=$(mktemp -d)
python3 -m zipfile -e var/golden-m2/case_numpy_opencv_compat/second/reproduction.zip "$replay_dir"
python3 "$replay_dir/replay.py"
```

在 WSL 2、Docker Engine 29.1.3 下，两轮均复现了两种原始故障。NumPy 回退补丁、OpenCV 升级补丁和 GBK 修复补丁的 SHA-256 前八位分别为 `5eee69e7`、`5d4f9383` 和 `8b40539c`，两轮一致。四份 ZIP 重演的主裁决均为 `VERIFIED_CONDITIONAL`。

### 任务账单联调

任务顶栏的“任务预算”始终显示整个任务的上限、已用、预留与剩余。勾选“仅看所选运行”只筛选明细。金额用美元，执行时间用秒，金额最多显示六位小数。展开报告底部的“运行账单”查看本次运行的分项汇总，勾选“查看整个任务”可包含运行前的检索与历次消耗。展开“逐笔明细与计算依据”核对预估、实测、未结算预留和人工核销。工作流耗时已包含内部调用，下载或调度未记录时不按零计算。MSW 的 `/tasks/demo-8/report` 提供示例。账单存储验证见 `backend/tests/test_budget_ledger.py`。

模型服务提供总 Token 时按实结算。缺少总数时优先合计输入和输出，仅对缺失部分按 UTF-8 字节估算。在模型配置中按美元/百万 Token 填写非负费率，最多三位小数，只有确认免费时才填 0。保存时乘以 1000 换回每千 Token 的整数微美元费率，回读时反向换算。导入的旧配置可继续沿用 `REPROAGENT_MODEL_USD_MICROS_PER_1K_TOKENS`，API 和 Worker 应保持一致。无报价时拒绝有限金额下的模型预留。估算不能保证单次返回量，超额仍完整记录。检索与本机计算仅统计轮次、耗时及迭代，不引入第三方价格。未结算记录保留预留，人工核实后再结算。

### 运行历史联调

在 `apps/web/` 运行 `npm test -- RunHistory ReportWorkspace RunActions`。浏览器打开报告，选择“运行记录”与“并排对比”后刷新。URL 的 `run` 和 `compare` 分别固定同一任务的两次运行。核对两侧的运行序号、时间、资料包版本与方案标题。左右可独立切换尝试，主裁决保持不变。按阶段和断言编号核对预期、实际值、通过状态及单侧缺失。判据通过任务、资料包编号、版本、摘要和所属 Run 匹配。选择“跟随最新运行”退出历史视图。

使用临时库清理报告、补丁、复现包或冻结附件后重新打开报告。展开归档摘要，点击文件大小核对 SHA-256，确认失效文件没有预览和下载入口。再克隆任务，核对缺失附件的重传提示及源任务状态。跨任务读取必须返回 404。

2026-12-15 使用生产构建、Chromium、真实 API 和 `CandidateHistoryDrill` 离线 Worker 联调。重跑请求重放后只新增一次运行，旧账单与报告未变。[两次运行并排对比](m2-e2e/part1-run-comparison.png)时，右侧选择未解决的候选，独立验证的实际值从 1 变为 2，两侧主裁决保持不变。两侧下载的补丁、报告和 ZIP 共六份，SHA-256 均匹配。[清理四份文件后](m2-e2e/part1-run-archive.png)仍能回读归档。清理前克隆的草稿有独立附件，清理后克隆提示补传 `reproduce.py`。两次克隆均无法读取原任务的运行、账单和报告工件。此样例不调用外部模型与 Docker。

### NumPy 与 OpenCV 双候选报告页联测

准备好上面的 Python 基础镜像及 wheel 目录后，在仓库根目录构建 Web 工作台，安装验收用的 Chromium 并运行[联测脚本](../tests/e2e_cases/verify_opencv_report.py)。Playwright 由 uv 临时加载。Linux 缺少浏览器系统库时可给安装命令加 `--with-deps`。每次使用新的输出目录。

```sh
(cd apps/web && npm ci && npm run build)
uv run --locked --project backend --with playwright==1.56.0 python -m playwright install chromium --only-shell
uv run --locked --project backend --with playwright==1.56.0 python tests/e2e_cases/verify_opencv_report.py \
  --output var/opencv-report
```

脚本固定研究方案和补丁，通过本地 API 创建两个任务并分别确认目标和方案。两个 Worker 共享一个沙箱名额，第二个任务排队等待。两个任务以相反顺序执行候选，每个候选从本任务的同一基线开始，在独立容器中执行和复验。

在输出目录的 `reference-first/` 和 `alternative-first/` 中查看两种执行顺序的页面截图、执行日志、补丁、独立验证证据、原始报告与复现包。脚本在 Chromium 中切换候选，核对主裁决、当前裁决和断言，预览日志与补丁，逐项校验下载内容的字节数和 SHA-256。还会核对报告、原始断言与 ZIP 内容，检查替换任务编号后访问相同资源返回 404。

2026-12-14 在 WSL 2、Docker Engine 29.1.3 和 Chromium 141 下实测。10 个沙箱并发峰值为 1，结束后全部销毁。下表按执行顺序列出标识和补丁 SHA-256 的前八位。

| 基线 | 快照 | 候选 | 尝试 | 沙箱 | 补丁摘要 | 修复断言 |
| --- | --- | --- | --- | --- | --- | --- |
| 8386e40f | 90cc8e90 | 回退 NumPy | 16bfa7da | b775a76d | 5eee69e7 | 3/3 通过 |
| 8386e40f | 90cc8e90 | 升级 OpenCV | 411757de | 49cca2b0 | 5d4f9383 | 2/3 通过 |
| 9ace8e12 | 8f2fdfa6 | 升级 OpenCV | aaefca77 | 2b7409ce | 5d4f9383 | 2/3 通过 |
| 9ace8e12 | 8f2fdfa6 | 回退 NumPy | 822bae5b | 042a8709 | 5eee69e7 | 3/3 通过 |

[切换至升级 OpenCV 的备选方案](m2-e2e/opencv-alternative.png)后，报告页显示 `keep_opencv` 失败，主裁决仍来自回退 NumPy 的方案。16 份浏览器下载文件均与 API 工件一致，18 次跨任务请求全部返回 404。分别解压两份下载的 ZIP 并执行其中的 `replay.py`，主裁决均为 `VERIFIED_CONDITIONAL`。依赖缓存耗时对比见[单机配额与多候选验收](#单机配额与多候选验收)。

## pandas CSV Int64 黄金案例

真实 Web 双入口、独立负对照和下载包重演的证据见 [M1 联合验收记录](m1-e2e/README.md)。

该夹具供 M1 联调使用，需要 uv 和 Git。它使用独立的 Python 3.11 环境，锁定 pandas 2.2.3 和 NumPy 1.26.4。从仓库根目录运行以下命令。

```sh
uv sync --locked --project tests/e2e_cases/case_pandas_csv_dtype --python 3.11
uv run --locked --project tests/e2e_cases/case_pandas_csv_dtype python tests/e2e_cases/case_pandas_csv_dtype/run_case.py
uv run --locked --project tests/e2e_cases/case_pandas_csv_dtype python -m unittest discover -s tests/e2e_cases/case_pandas_csv_dtype -p test_fixture.py -v
```

重演器连续三次确认原始脚本因 `id` 列被推断为 `float64` 而触发业务断言，再在临时副本应用参考补丁。冻结 Oracle 验证 `id` 列为 `Int64`、缺失值保留为 `<NA>`、非空整数值和顺序保持一致。成功时输出 `PASS`，日志和逐项断言结果保存在 `var/golden-pandas-case/<run_id>/`。

### 独立验证器验收

从仓库根目录运行验证器的离线单元测试。

```sh
uv run --locked --project backend python -m unittest discover -s backend/tests -p test_verification.py -v
```

真实容器验收需要满足 [Docker 沙箱运行时](#docker-沙箱运行时)的要求。按黄金案例的 [uv.lock](../tests/e2e_cases/case_pandas_csv_dtype/uv.lock) 准备与容器 CPU 架构和 CPython 3.11 匹配的 Linux wheel，核对 SHA-256 后放入专用目录。从仓库根目录执行，将 `--wheelhouse` 指向该目录。

```sh
uv run --locked --project backend python tests/e2e_cases/case_pandas_csv_dtype/verify_with_docker.py --wheelhouse /absolute/path/to/wheels
```

脚本直接调用验证器。已修复输入应返回 `NOT_REPRODUCED` 并跳过修复。原始输入复现故障后，脚本应用参考补丁，在全新断网容器中验证，预期输出 `VERIFIED_CONDITIONAL: 3/3`。两次裁决和原始证据默认保存在 `var/issue25-verification/<run_id>/`。

### 报告和复现包验收

在仓库根目录使用同一 wheel 目录生成报告和复现包。导出选项会将实际运行的 Docker 镜像、匹配的离线 wheels、冻结 Oracle、`changes.patch` 和原始证据收入 ZIP。

```sh
uv run --locked --project backend python tests/e2e_cases/case_pandas_csv_dtype/verify_with_docker.py \
  --wheelhouse /absolute/path/to/wheels --export-reproduction --output var/pandas-export
replay_dir=$(mktemp -d)
python3 -m zipfile -e var/pandas-export/reproduction.zip "$replay_dir"
(cd "$replay_dir" && python3 replay.py)
```

重演只需要 Linux 或 WSL 2 上的 Python 3.10+、本地 Docker Engine 和 Git。若本地缺少指定镜像，会从归档加载。脚本在断网容器重跑原始故障，应用补丁后在另一个容器检查只读 Oracle，并逐项对照原始裁决、三阶段状态与断言结果。有差异时以非零状态退出。复现包保留原始获准输入和日志，分享前按原始工件的数据权限处理。

## 分层验证回归

在仓库根目录的 Linux 或 WSL 环境运行，Docker 需已有 `python:3.11-slim-bookworm`。

```bash
backend/.venv/bin/python -m unittest discover -s backend/tests -p test_layered_verification.py
backend/.venv/bin/python tests/e2e_cases/verify_layered.py
```

第二项使用受控输入触发验收异常，跨容器复用已保存的修复，验证探索型检查和 ZIP 离线回放。真实产品验收还需从首页发送示例和自动加入的附件，按页面问题澄清，审阅模型生成的目标和规则。保留首次失败记录，分别报告用户流程与受控测试。对于只调整 NumPy 依赖的首页 OpenCV 复现包，运行 `backend/.venv/bin/python tests/e2e_cases/verify_opencv_negative.py <下载的 ZIP 路径>`，在临时工作区中检查未声明改动和通道互换，再复核原包。
