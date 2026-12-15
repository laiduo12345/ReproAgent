# M2 联合验收中的 Part 2 事件游标续读

本记录对应 [#62 的弱网与多案验收](https://github.com/laiduo12345/ReproAgent/issues/62)中的 API 续读。以 `87bc96a` 为基线，使用本机真实 HTTP、临时 SQLite 和离线 Worker。研究和执行阶段分别关闭 SSE 响应，再打开新的 HTTP 连接。

## 结果

| 场景 | 续读方式 | 对账结果 |
| --- | --- | --- |
| 研究开始后断线 | `Last-Event-ID` 从最后一帧继续，优先于旧 `after_seq` | 补回 127 条，包含 125 条研究来源事件和草稿发布状态 |
| 执行开始后断线 | `GET /events` 按 `cursor` 续读，每页至多 17 条 | 10 页补回 155 条，包含 143 条按序执行日志和唯一的 `report.ready` |
| REST 补完到 SSE 重连之间写入新消息 | 以最后一条补回事件的 `event_id` 作为 `Last-Event-ID` | 收到 1 条新消息事件，然后收到空闲心跳 |

合并首屏、断线前已收到的事件和各段续读结果，共 289 条。逐条比较完整 HTTP 历史及 SQLite 的事件编号、序号、类型和 Run 归属，丢失、重复和乱序均为 0。测试在断线期间写入其他任务的事件，核对全局序号跳号时仍只回放当前任务。用最终游标继续分页返回空页。

## 复跑

在 `backend/` 运行以下命令。

```bash
PYTHONPATH=tests uv run --locked python -m unittest -v \
  test_task_api.TaskApiTests.test_long_research_and_execution_resume_without_lost_or_repeated_events
```

浏览器弱网恢复和三类真实案例继续由 [#62 联合验收](https://github.com/laiduo12345/ReproAgent/issues/62)跟踪。
