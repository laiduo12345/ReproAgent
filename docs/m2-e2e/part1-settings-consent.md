# UI-06 与首次外发验收

2026-12-15 · [#50](https://github.com/laiduo12345/ReproAgent/issues/50) · [#62 联合验收](https://github.com/laiduo12345/ReproAgent/issues/62) · [代码 d752b8e](https://github.com/laiduo12345/ReproAgent/commit/d752b8eaab5a7b6608911a319ab9e019bb51d0e1) · [分支 CI](https://github.com/laiduo12345/ReproAgent/actions?query=branch%3Afix%2Fweb-settings-consent)

Chrome 普通模式禁用 MSW。WSL 2 中的真实模式 API、常驻 Worker 和独立 Supervisor 共用临时 SQLite，Docker 执行合成案例。模型由两个本机 HTTP 接收端按请求返回固定答案。API 和 Worker 进程在公开资料 HTTP 请求组装后接管传输，保留路径解析与参数校验。该演练不调用公网模型，不衡量模型解题能力。浏览器与容器演练以 `9597949` 加本次改动运行，随后在 `9971e94` 上复跑契约、构建和回归。

## 告知与实际请求

[建单告知截图](part1-consent.png) · [设置与清理终态截图](part1-settings.png)

| 操作 | 观察结果 |
| --- | --- |
| 首页文本、传统表单、URL、附件、报告克隆 | 每项先取消，新增任务与接收端请求均为 0。再次提交并同意后各新增 1 个任务。文本、传统表单与附件各触发 1 次澄清，URL 触发 1 次导入和 1 次澄清。克隆未外发，新草稿关联原 Run。 |
| 授权变化 | 首页任务 `40f86d59952140c2ad80d68420823a76` 保存首份告知。换模型后页面显示范围变更，发送被拒后仍能查到原告知和 1/30 的记录，接收端增量为 0。同主机只换路径、只换模型及旧版告知由接口测试覆盖。 |
| 限额与内容核验 | 在 `test_real_runtime.py` 使用 6 次上限。GitHub 导入只发资源标识，澄清收到样例正文。文档读取访问允许站点，补研检索分别发送到 GitHub 和 Stack Exchange。工件摘录进入研究模型，没有出现在公开检索中。4 次资料请求和 2 次模型请求后，继续导入、检索、读取文档的新增请求均为 0。 |
| 独立测试 | 页面取消时模型请求为 0，确认后只收到 1 次 ping，配置不变。保存时探测增量为 0。分别验证 401、模型不存在、端点不可达和服务错误。接口测试另覆盖 120 秒过期、跨角色、改草稿或凭据、重放与授权混用。 |

## 角色切换与凭据

不重启 API 和 Worker，先改 Research，再改 Execution。任务 `3552795c620a4d97a4a7d1af903b2642` 的澄清和研究各命中一次 Research v2，执行修复命中一次 Execution v2。两次公开检索分别到达两个平台的测试传输层。Run `run-945ae3b0e5904238be2bffe38bee257d` 使用真实 Docker 完成基线、修复与独立检查，返回 `VERIFIED_CONDITIONAL`。

- Windows 凭据管理器使用一次性合成密钥。替换后重建 API，模型探测核对鉴权成功，清除后引用与凭据均不存在。检查本次日志和临时库没有密钥。Web 测试核对浏览器存储、查询及变更缓存。后端另查事件、落盘工件和 Docker 环境。
- Codex App Server 测试进程先返回已有登录账户，再在回合结束时报告 `unauthorized`。设置测试显示登录失效。API 测试注入同类失败，保留首条消息、1 次请求及报告的 7 Token。更换角色配置后旧授权无新增调用，重新确认的新任务成功调用回环模型。此项使用协议样例，未对真实账户制造续期故障。

## 资源与预算

从设置页操作专用任务 `ba2e4676136e421db8458726f3a6f430` 的三个容器。配额为 500 毫核、256 MiB、32 个进程。页面显示 CPU 和内存采样，未采样的进程数显示为未知。控制请求均返回 202。保留后检查 Docker 已停止，页面运行时长固定。下表为 `sandbox_cleanups` 的顺序记录，三个容器最终均已移除，前述 Run 的报告仍可读取。

| 沙箱 ID | 操作 | 清理结果 |
| --- | --- | --- |
| `2b58d852c1564f0394ab748d2429adae` | 默认停止 | `stop → destroyed` |
| `cbc5920e723847dd94921f9b28b600fb` | 停止保留，手动释放 | `stop → retained`，`release → destroyed` |
| `2bdea985a04646e9acf523146e648554` | 停止保留至 TTL | `stop → retained`，`ttl_expired → destroyed` |

先建空任务 A（`be8650fd85764d46a50fb4dc551b351b`），再保存默认值。另一标签页用旧修订提交返回 409，重新读取后看到新值。费用先填 0 再清空，依次回读为 0 和 null。重启 API 后原授权记录保持一致。新建 B（`db7a1c068ec0406b992a9dca93c31260`）后才首次建卡。A 自动澄清仍用 3 轮和 120000 毫秒，B 手工建卡使用 5 轮和 121009 毫秒。既有冻结目标未改变。390 像素宽度下页面没有横向溢出。

## 复核入口

按照[开发指南](../development.md#ui-06-资源与模型)准备环境。上述截图来自一次浏览器演练，自动化测试可分别复核各层行为。

- 在 `apps/web/` 运行 `npm run build`、`npm test` 和 `npm test -- --sequence.shuffle --sequence.seed=50`。普通和随机顺序各通过 168 项。使用 CI 的 Python 3.12 重新生成 OpenAPI 和 TypeScript 类型，差异为空。
- 在 `backend/` 运行 `uv run --locked python -m unittest discover -s tests -p test_real_runtime.py -v`。分别换用 `test_model_settings.py`、`test_agent_adapters.py`、`test_task_api.py`、`test_run_actions.py` 和 `test_api_contract.py`。这六组共 69 项通过。
- 在 WSL 2 的 `backend/` 运行 `REPROAGENT_DOCKER_TESTS=1 uv run --locked python -m unittest discover -s tests -p test_supervisor.py -v`，再换用 `test_docker_sandbox_provider.py`。分别通过 27 项和 13 项，未跳过。
