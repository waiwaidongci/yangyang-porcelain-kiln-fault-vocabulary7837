# HTTP 接口

| 方法 | 路径 | 响应 |
| --- | --- | --- |
| GET | /health | 数据库就绪状态与 WAL 模式 |
| GET | /v1/actions | 可执行的业务动作名 |
| POST | /v1/actions/{action} | 执行 JSON 对象并返回 result 及 replayed |
| GET | /v1/audit?limit=25 | 最近已提交动作，limit 可取 1–100 |

POST 请求使用 application/json 和固定 Content-Length，最多 256 KiB。错误返回
`{"error":{"code":"…","message":"…"}}`。400 表示请求格式错误，404 表示路由或动作
不存在，409 表示状态冲突，422 表示业务参数非法，503 表示暂时不可用。

只有明确声明可重放的动作才使用 Idempotency-Key。业务读取始终重新读取状态或权限。
审计接口只返回动作、时间和输入摘要。

可重放动作（当前为 `publication-coverage`）在带 `Idempotency-Key` 调用时，首次
请求写入回执，相同键加相同负载的重试原样返回已交出的结果并标记 `replayed: true`，
不新增报告也不改写结果；键复用在不同负载上返回 409。`publication-coverage` 的份额
依据当前生效发布版实际覆盖的温区计算，结果按 `generation`、`scope`、`boundary_unit`
持久化为带 `report` 编号与 `fingerprint` 的可回查报告；同一报告的后续读取走 WAL 只读
快照。`boundary_unit` 取 `C`（默认）或 `F`，等值华氏边界不改变份额与覆盖温区。
