<div align="center">

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/hero-banner-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/hero-banner-light.svg">
  <img alt="ReproAgent — 面向开发者的自动化排错研究与可信复现验证平台" src="docs/assets/hero-banner-dark.svg" width="100%">
</picture>

<br />

<p>
  <a href="https://github.com/laiduo12345/ReproAgent/actions/workflows/ci.yml">
    <img src="https://img.shields.io/github/actions/workflow/status/laiduo12345/ReproAgent/ci.yml?branch=main&style=flat-square&logo=github&label=CI" alt="CI Status" />
  </a>
  <img src="https://img.shields.io/badge/Python-3.12+-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.12+" />
  <img src="https://img.shields.io/badge/Sandbox-Docker-2496ED?style=flat-square&logo=docker&logoColor=white" alt="Docker Sandbox" />
  <img src="https://img.shields.io/badge/Host-Windows%20WSL2%20%7C%20Linux-4F46E5?style=flat-square" alt="Host Support" />
  <img src="https://img.shields.io/badge/Clients-Web%20%7C%20Desktop%20%7C%20Android%20%7C%20Extension-10B981?style=flat-square" alt="Clients" />
</p>

<p>
  <strong>面向开发者的自动化排错研究与可信复现验证平台</strong><br />
  自动梳理问题、检索解法、在隔离沙箱中复现与验证候选方案，并交付可离线重演的证据报告<br />
  <sub>当前默认内置 Python 实验环境，覆盖代码逻辑缺陷、数据处理异常、配置错误与依赖冲突等场景</sub>
</p>

<p>
  <a href="#它是怎么工作的">它是怎么工作的</a> ·
  <a href="#核心亮点">核心亮点</a> ·
  <a href="#界面预览">界面预览</a> ·
  <a href="#多端互联">多端互联</a> ·
  <a href="#快速部署">快速部署</a> ·
  <a href="#文档索引">文档索引</a>
</p>

</div>

---

## 它是怎么工作的

遇到棘手 Bug、配置或依赖冲突，或者想验证社区里某个方案靠不靠谱？把问题、代码或技术帖子交给 ReproAgent，它会沿着下面四步自动推进，并在关键节点先请你把关：

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/workflow-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/workflow-light.svg">
  <img alt="ReproAgent 四步闭环流程图" src="docs/assets/workflow-dark.svg" width="100%">
</picture>

---

## 核心亮点

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/highlights-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/highlights-light.svg">
  <img alt="ReproAgent 核心亮点" src="docs/assets/highlights-dark.svg" width="100%">
</picture>

---

## 界面预览

<table>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/images/task-resources-review.png">
        <img src="docs/images/task-resources-review.png" alt="对话澄清与候选方案" width="100%" />
      </a>
      <p align="center"><strong>1. 对话梳理 + 候选方案</strong><br />聊清问题目标，随时调配 CPU / 内存 / 磁盘上限</p>
    </td>
    <td width="50%" valign="top">
      <a href="docs/images/task-resources-full-review.png">
        <img src="docs/images/task-resources-full-review.png" alt="方案审阅与实验资料包" width="100%" />
      </a>
      <p align="center"><strong>2. 方案审阅与边界锁定</strong><br />动手前核对改动范围、验收条件与联网策略</p>
    </td>
  </tr>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/images/sandbox-default.png">
        <img src="docs/images/sandbox-default.png" alt="本地 Docker 沙箱管理" width="100%" />
      </a>
      <p align="center"><strong>3. 独立沙箱监控与回收</strong><br />实时查看各容器资源占用，支持一键停止与释放</p>
    </td>
    <td width="50%" valign="top">
      <a href="docs/m2-e2e/opencv-alternative.png">
        <img src="docs/m2-e2e/opencv-alternative.png" alt="独立验证报告与离线复现包" width="100%" />
      </a>
      <p align="center"><strong>4. 断网验收报告与复现包</strong><br />对比修复前后断言、查看 Git 补丁并下载离线 ZIP</p>
    </td>
  </tr>
</table>

<details>
<summary><strong>展开查看更多界面</strong>（多方案并排对比 · 双角色模型配置 · 移动端适配）</summary>
<br />
<table>
  <tr>
    <td width="50%" valign="top">
      <a href="docs/m2-e2e/joint-comparison.png">
        <img src="docs/m2-e2e/joint-comparison.png" alt="多方案并排断言对比" width="100%" />
      </a>
      <p align="center"><strong>多方案并排对比</strong><br />直观对比不同修复方案的断言通过情况与成本</p>
    </td>
    <td width="50%" valign="top">
      <a href="docs/m2-e2e/part1-settings.png">
        <img src="docs/m2-e2e/part1-settings.png" alt="资源与双角色模型配置" width="100%" />
      </a>
      <p align="center"><strong>双角色模型配置</strong><br />为研究与执行分别指定供应商、模型与默认配额</p>
    </td>
  </tr>
</table>
<table>
  <tr>
    <td width="50%" align="center" valign="top">
      <a href="docs/images/task-resources-mobile.png">
        <img src="docs/images/task-resources-mobile.png" alt="移动端方案审阅" width="52%" />
      </a>
      <p align="center"><strong>移动端 · 方案审阅与资源调整</strong></p>
    </td>
    <td width="50%" align="center" valign="top">
      <a href="docs/images/sandbox-mobile.png">
        <img src="docs/images/sandbox-mobile.png" alt="移动端沙箱管理" width="52%" />
      </a>
      <p align="center"><strong>移动端 · 沙箱状态与操作</strong></p>
    </td>
  </tr>
</table>
</details>

---

## 多端互联

只需在一台主力电脑或局域网主机上启动服务，浏览器、Chrome/Edge 插件、Windows 和 Android 客户端即可按密码连接同一工作台；客户端关闭后，主机上的实验仍会继续运行。

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/topology-dark.svg">
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/topology-light.svg">
  <img alt="ReproAgent 单机自托管与多端互联拓扑" src="docs/assets/topology-dark.svg" width="100%">
</picture>

---

## 快速部署

### 1. 一键主机包（推荐）

完整主机包内置 Web 工作台、服务端、Python、Git 及基础实验镜像，首次启动可离线完成。

| 主机系统 | 前置准备 | 启动方式 |
| --- | --- | --- |
| **Windows x64** | 启用 **WSL 2**（如 Ubuntu）与 **Docker Desktop**，并在 Docker Desktop 中勾选该发行版的 WSL Integration | 双击运行 `ReproAgent-Setup.exe`，按引导完成环境检测并启动（提供托盘管理器） |
| **Linux x86-64** | glibc 系统，当前用户可用 Docker CLI 与本机 `/var/run/docker.sock`（需启用 cgroup v2 与资源限制） | 解压后进入目录运行 `./reproagent up` |

```bash
# Linux x86-64 示例
tar xzf ReproAgent-linux-x86_64.tar.gz
cd reproagent
./reproagent up
```

### 2. 配置模型并开始实验

1. 启动后默认仅在**本机回环地址**开放工作台（默认 `http://127.0.0.1:8020`，如遇端口占用以启动器提示为准）。
2. 打开工作台 → **资源与模型** → **模型配置**，接入支持工具调用的 **OpenAI 兼容 Chat Completions API**，设置供应商、服务端点、API Key 及 **Research / Execution** 两个角色的默认模型。
3. 如需从手机、其他电脑或浏览器扩展连接，请按 [局域网多端访问指南](docs/development.md#局域网多端访问) 设置实例密码并开启局域网监听。

> 常用主机运维命令：`./reproagent status`（查看状态）· `./reproagent doctor`（环境诊断）· `./reproagent logs`（查看日志）· `./reproagent replay <复现包目录>`（离线重演）  
> 详细安装、校验、局域网配置、升级与恢复见 [完整主机包指南](docs/development.md#完整主机包) 与 [远程工作台与客户端](docs/development.md#远程工作台与客户端)。

<details>
<summary><strong>从源码本地启动（开发者）</strong></summary>

源码开发需要 **Python 3.12+**、**uv** 与 **Node.js 22.12+**。以下命令以离线 Stub 模式快速启动工作台（无需配置模型或 Docker）：

```bash
# 终端 1：启动后端 API（PowerShell 请先执行 $env:REPROAGENT_API_MODE = "stub"）
cd backend
uv sync --locked
REPROAGENT_API_MODE=stub uv run --locked uvicorn reproagent.api.main:app --reload --port 8010

# 终端 2：启动前端 Web 工作台（默认访问 http://127.0.0.1:5173）
cd apps/web
npm ci
npm run dev
```

真实实验与多进程部署（API + Worker + Resource Supervisor）详见 [开发指南](docs/development.md#本地启动)。

</details>

---

## 文档索引

| 面向读者 | 文档 | 内容说明 |
| --- | --- | --- |
| **部署与使用** | [完整主机包与运维](docs/development.md#完整主机包) · [远程工作台与客户端](docs/development.md#远程工作台与客户端) | 安装、环境检查、局域网多端接入、升级回滚与离线回放 |
| **开发与协作** | [开发指南](docs/development.md) · [API 契约](docs/api.md) · [代码协作规范](docs/contributing.md) | 本地联调、构建打包、接口契约与分支 PR 规范 |
| **架构与验收** | [系统架构](docs/architecture.md) · [模块契约](docs/work-division-and-contracts.md) · [阶段 6 验收](docs/phase-6-acceptance.md) | 进程边界、沙箱与独立验证机制、环境规划与五例验收 |
| **阶段设计资料** | [ReproAgent SRS](docs/reference/srs/ReproAgent_SRS.pdf) · [Assignment 2 系统设计](docs/reference/assignment2/assignment2.md) | 前期需求规格说明与系统设计基线文档 |
