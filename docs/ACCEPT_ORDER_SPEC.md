# accept_order 受理接口规格

`OrderOrchestrator.accept_order(customer_id, lines, day, *, requested_by="agent", idempotency_key=None)`

## 幂等约定

订单受理链：信用校验（fail-closed）→ 取价 → `kernel.reserve_credit`
（信用占用）→ 订单提案（pending 确认车道）。

网络抖动重发、前端重复提交、消息队列 at-least-once 重投都会让同一笔业务
被受理多次。重试必须满足：

- 只生成一张订单（同一 `order_ref`）；
- 只占用一次信用额度（同一 `credit_reservation.stable_id`）。

### `idempotency_key`

调用方生成，建议 `sha256(tenant_id | customer_id | day | lines_hash)`，在重试
时**原样复用**。提供该键时：

- `order_ref` 由 `tenant + idempotency_key` 确定性派生；
- `credit_stable` 由 `tenant + order_ref` 派生，因而内核 `reserve_credit`
  的 stable_id 幂等生效；
- 同一键再次调用返回首次结果（响应带 `"duplicate": true`），不追加订单
  事件、不二次占额；
- 已受理订单的重放先于冻结/取价检查，主数据后来变更不改变首次结果。

未提供 `idempotency_key` 时保留旧的随机单号行为（向后兼容），但订单**不幂等**，
网络重试/消息重投会重复下单并重复占额；服务端记 warning 日志。

### 响应字段

`accepted` / `order_ref` / `status` / `request_id` / `amount_total` /
`currency` / `credit_reservation{stable_id, amount}` / `priced_lines`；
重放响应额外带 `duplicate: true`。

额度不足时返回 `accepted: false, stage: "credit_check"` 与额度明细
（`limit` / `ar_balance` / `reserved` / `available` / `requested_amount` /
`shortfall` / `currency`），不落订单、不占额度。
