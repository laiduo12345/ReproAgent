# ReproAgent

ReproAgent 是用于复现、修复和验证 Python 程序问题的自托管工具，支持代码逻辑错误、数据处理异常、配置错误和依赖冲突等场景。研究与执行模型统一通过支持工具调用的 OpenAI 兼容 Chat Completions API 接入。可在 Web 工作台配置供应商、端点和两个角色的默认模型。

## 一键部署

主机先准备 Docker。Windows x64 还需启用 WSL 2 和 Docker Desktop 的发行版集成。使用完整主机包时，Windows 双击 `ReproAgent-Setup.exe`，Linux x86-64 解压后进入目录运行 `./reproagent up`。首次只开放本机工作台。在设置中配置研究与执行模型，即可开始实验。

- [安装、启用局域网访问、升级与恢复](docs/development.md#完整主机包)
- [手动部署 HTTPS 工作台、安装客户端与恢复登录](docs/development.md#远程工作台与客户端)
- [开发指南](docs/development.md)
- [自主配置实验环境与五例验收](docs/phase-6-acceptance.md)
- [系统架构](docs/architecture.md)
- [架构分工与模块契约](docs/work-division-and-contracts.md)
- [API 契约](docs/api.md)
- [代码协作规范](docs/contributing.md)
- 阶段设计资料：[ReproAgent SRS](docs/reference/srs/ReproAgent_SRS.pdf) · [Assignment 2 系统设计](docs/reference/assignment2/assignment2.md)
