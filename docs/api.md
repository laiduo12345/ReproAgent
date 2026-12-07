# API 契约

## `GET /api/health`

用于确认 API 进程可达。成功时返回 HTTP 200，响应体为 `{"status":"ok"}`。Web 工作台据此显示连接状态。

API 启动后可在 FastAPI 的交互式文档中查看接口结构并发起请求。[开发指南](development.md) · [FastAPI 接口文档](http://127.0.0.1:8010/docs)
