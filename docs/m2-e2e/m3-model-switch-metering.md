# M3 双模型切换与账单复验

对应 [#154](https://github.com/laiduo12345/ReproAgent/issues/154)。基线 5681714，使用 Windows Codex CLI 0.178.0-alpha.5 和已登录的 ChatGPT 账户。在临时 SQLite 数据库创建一个仅含合成算术信息的任务。每次切换只更新一个角色，旧授权返回 403。确认后两个重复提交各返回原回执，未产生新调用或扣费。Research 的下一回合从 API 发起，Execution 通过生产轮次绑定与计量入口发送合成提示。

| 调用 | 选定模型 | 供应商报告 token | 调用耗时 | 金额 |
| --- | --- | --- | --- | --- |
| Research 原回合 | gpt-6.3-astra | 14,621 | 11,866 ms | 未知 |
| Research 重新授权后 | gpt-6-luna | 15,401 | 10,151 ms | 未知 |
| Execution 重新授权后 | gpt-6-sol | 14,895 | 3,977 ms | 未知 |

三条账单操作标识不同，均已结算，token 预留余额为 0。原输入仍可回读。使用现有回合绑定，在本轮开始时冻结配置。切换只影响后续新回合，旧回合与新任务默认值的区别由离线回归覆盖。实测耗时包含适配器端到端调用。CLI 提供累计使用量，未取得可对账的美元金额。付费模型配置本地费率后按 token 估算，无法用本次 CLI 数据验证估算偏差。

第一次选了当前登录目录未列出的模型，切换后 API 返回 503。重新从 CLI 目录选型后，默认的 20,000 token 上限拦截了后续调用。上表来自单独的验收任务，创建前把默认上限提高到 150,000，真实调用未复用这些前次任务。真实 Execution 调用验证了角色和账单，容器内 Run 绑定还需实测。供应商账单和真实用量对照中的金额仍未覆盖。

离线测试用回环 HTTP 核对可计量的失败响应、重试、重复提交、独立操作、零剩余预留、未知金额和事件脱敏。登录失效、历史用量及候选 Run 绑定使用已有回归。在 backend 目录复跑。

```bash
uv run --locked python -m unittest discover -s tests -p test_catalog.py
uv run --locked python -m unittest discover -s tests -p test_model_settings.py
uv run --locked python -m unittest discover -s tests -p test_real_runtime.py
uv run --locked python ../tests/e2e_cases/verify_model_switch.py --base gpt-6.3-astra --research gpt-6-luna --execution gpt-6-sol --allow-outbound
```
