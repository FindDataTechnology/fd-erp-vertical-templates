"""取价引擎与采购/订单编排测试（add-supply-chain-vertical 任务 4.1/4.2/4.3/4.4）。

- 取价：生效期 / 出处 / 冲突拒绝 / 规则链溯源 / 无出处跳过留痕
- 采购编排：需求汇总 → PO 确认车道 → 推送留痕 → 到货预告 → 入库任务
- 订单编排：信用不足 fail-closed 拒单可解释 / 成功路径占用额度 / 取消回冲
- fail-closed：InProcess 客户端对未上线内核工具如实报错
"""
from __future__ import annotations

import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from fd_erp_vertical_templates.masterdata import MasterData
from fd_erp_vertical_templates.pricing import PricingRuleBook
from fd_erp_vertical_templates.orchestration import (
    OrderOrchestrator, ProcurementOrchestrator)
from fd_erp_vertical_templates.errors import TemplateError

DAY = "2026-11-07"


@pytest.fixture()
def md(tmp_path):
    m = MasterData("tpl-supply", tmp_path / "data")
    cid = m.confirm_request(
        m.create_entity("customer", {"code": "C001", "name": "客户甲"})
        ["request_id"], decided_by="owner")["entity_id"]
    sid = m.confirm_request(
        m.create_entity("supplier", {"code": "S001", "name": "供应商乙",
                                     "direct_ship": False})["request_id"],
        decided_by="owner")["entity_id"]
    for code in ("P001", "P002"):
        m.confirm_request(
            m.create_entity("product", {
                "code": code, "name": f"商品{code}",
                "units": [{"unit": "件", "kind": "base", "rate": 1},
                          {"unit": "箱", "kind": "purchase", "rate": 24}],
                "base_price": "100.00", "supplier_id": sid})["request_id"],
            decided_by="owner")
    ids = {"customer": cid, "supplier": sid}
    return m, ids


# ---- 取价引擎 ----

def _rule(layer, *, product="*", customer="*", price=None, pct=None,
          vf="2026-01-01", vt="2026-12-31", source="policy/test/v1"):
    r = {"layer": layer, "scope": {"product_code": product,
                                   "customer_id": customer},
         "valid_from": vf, "valid_to": vt, "rate_source": source}
    if price is not None:
        r["price"] = price
    if pct is not None:
        r["discount_pct"] = pct
    return r


def test_pricing_rule_chain_and_validity(tmp_path, md):
    m, _ = md
    book = PricingRuleBook("tpl-supply", tmp_path / "data", master=m)
    req = book.add_rule(_rule("customer_price", customer="C001", price="88.00",
                              source="policy/customer-C001/2026"))
    book.confirm_rule(req["request_id"])
    req2 = book.add_rule(_rule("promo", price="92.00",
                               vf="2026-11-01", vt="2026-11-30",
                               source="promo/double11/2026"))
    book.confirm_rule(req2["request_id"])
    req3 = book.add_rule(_rule("coupon", pct=10, vf="2026-11-01", vt="2026-11-30",
                               source="coupon/template/nov"))
    book.confirm_rule(req3["request_id"])
    out = book.resolve_price("tpl-supply", "C001", "P001", DAY, qty=2)
    # 层语义：客户价 88 覆盖基础价 100 → 活动价 92 覆盖 → 券 9 折 = 82.8
    assert out["base_price"] == "100.00"
    assert out["unit_price"] == "82.8"
    assert out["line_total"] == "165.6"
    layers = [c["layer"] for c in out["rule_chain"]]
    assert layers == ["customer_price", "promo", "coupon"]
    assert all(c["rate_source"] for c in out["rule_chain"])  # 逐规则带出处


def test_pricing_out_of_validity_and_wildcard_fallback(tmp_path, md):
    m, _ = md
    book = PricingRuleBook("tpl-supply", tmp_path / "data", master=m)
    req = book.add_rule(_rule("promo", price="50.00",
                              vf="2026-01-01", vt="2026-06-30"))
    book.confirm_rule(req["request_id"])
    out = book.resolve_price("tpl-supply", "C001", "P001", DAY, qty=1)
    assert out["unit_price"] == "100"  # 过效期不参与，回落基础价
    assert out["rule_chain"] == []


def test_pricing_unsourced_rule_rejected_and_skipped(tmp_path, md):
    m, _ = md
    book = PricingRuleBook("tpl-supply", tmp_path / "data", master=m)
    with pytest.raises(TemplateError) as ei:  # 配置面：无出处拒绝
        book.add_rule(_rule("customer_price", price="66.00", source=""))
    assert "rate_source" in ei.value.message
    # 防御面：绕过配置塞入的无出处规则不参与取价并留痕
    from fd_erp_vertical_templates.eventlog import EventLog
    log = EventLog(tmp_path / "data" / "pricing-rules-tpl-supply.jsonl")
    log.append({"schema": "erp-pricing-rules/v1", "event": "add_rule",
                "request_id": "x", "rule_id": "R-unsourced", "tenant_id": "tpl-supply",
                "rule": _rule("customer_price", price="66.00", source=""),
                "status": "confirmed", "requested_by": "test"})
    out = book.resolve_price("tpl-supply", "C001", "P001", DAY, qty=1)
    assert out["unit_price"] == "100"
    assert [s["rule_id"] for s in out["unsourced_skipped"]] == ["R-unsourced"]


def test_pricing_conflict_rejected(tmp_path, md):
    m, _ = md
    book = PricingRuleBook("tpl-supply", tmp_path / "data", master=m)
    req = book.add_rule(_rule("customer_price", customer="C001", price="88.00"))
    book.confirm_rule(req["request_id"])
    with pytest.raises(TemplateError) as ei:  # 同层同维度 + 生效期重叠
        book.add_rule(_rule("customer_price", customer="C001", price="77.00"))
    assert "规则冲突" in ei.value.message
    # 生效期不重叠可配
    ok = book.add_rule(_rule("customer_price", customer="C001", price="77.00",
                             vf="2027-01-01", vt="2027-12-31"))
    assert ok["status"] == "pending"
    book.reject_rule(ok["request_id"], "作废")
    # 被拒绝的规则不构成冲突（拒绝留痕不参与比较）
    redo = book.add_rule(_rule("customer_price", customer="C001", price="77.00",
                               vf="2027-01-01", vt="2027-12-31"))
    assert redo["status"] == "pending"


# ---- 零售取价层（change establish-ai-native-ecommerce-stack 0.1/0.2）----

def _retail_rule(*, product="*", channel="*", price="120.00",
                 vf="2026-01-01", vt="2027-12-31", source="retail/price-list/v1"):
    return {"layer": "retail",
            "scope": {"product_code": product, "channel_id": channel},
            "price": price, "valid_from": vf, "valid_to": vt,
            "rate_source": source}


def test_retail_rule_requires_rate_source(tmp_path, md):
    m, _ = md
    book = PricingRuleBook("tpl-supply", tmp_path / "data", master=m)
    with pytest.raises(TemplateError) as ei:
        book.add_rule(_retail_rule(source=""))
    assert "rate_source" in ei.value.message


def test_retail_scope_is_channel_not_customer(tmp_path, md):
    m, _ = md
    book = PricingRuleBook("tpl-supply", tmp_path / "data", master=m)
    # 零售层的作用域维度是 channel_id；缺 channel_id 不报错（通配），但层名必须合法
    ok = book.add_rule(_retail_rule(channel="retail-online"))
    book.confirm_rule(ok["request_id"])
    out = book.resolve_retail_price("tpl-supply", "retail-online", "P001", DAY)
    assert out["sellable"] is True and out["unit_price"] == "120"


def test_retail_price_does_not_fall_back_to_b2b_layers(tmp_path, md):
    m, _ = md
    book = PricingRuleBook("tpl-supply", tmp_path / "data", master=m)
    # 只有 B2B 三层价目，没有任何 retail 规则
    req = book.add_rule(_rule("customer_price", customer="C001", price="88.00"))
    book.confirm_rule(req["request_id"])
    req2 = book.add_rule(_rule("promo", price="92.00"))
    book.confirm_rule(req2["request_id"])
    out = book.resolve_retail_price("tpl-supply", "retail-online", "P001", DAY)
    assert out["sellable"] is False
    assert out["rule_chain"] == []
    assert "无可售零售价" in out["reason"]

    # 反向：B2B 取价（resolve_price）不因零售规则存在而拿到 120
    b2b = book.resolve_price("tpl-supply", "C001", "P001", DAY)
    assert "retail" not in [c["layer"] for c in b2b["rule_chain"]]


def test_retail_price_does_not_use_base_price(tmp_path, md):
    m, _ = md
    book = PricingRuleBook("tpl-supply", tmp_path / "data", master=m)
    # 商品主档有 base_price=100，但零售层无规则 → 不可售，不得回落 100
    out = book.resolve_retail_price("tpl-supply", "retail-online", "P001", DAY)
    assert out["sellable"] is False
    assert "unit_price" not in out


def test_retail_channel_scoped_price_wins_over_wildcard(tmp_path, md):
    m, _ = md
    book = PricingRuleBook("tpl-supply", tmp_path / "data", master=m)
    w = book.add_rule(_retail_rule(price="150.00"))
    book.confirm_rule(w["request_id"])
    s = book.add_rule(_retail_rule(channel="retail-online", price="120.00"))
    book.confirm_rule(s["request_id"])
    out = book.resolve_retail_price("tpl-supply", "retail-online", "P001", DAY)
    assert out["unit_price"] == "120"  # 更具体作用域优先
    other = book.resolve_retail_price("tpl-supply", "retail-offline", "P001", DAY)
    assert other["unit_price"] == "150"  # 通配兜底


# ---- 采购编排 ----

def test_procurement_full_flow(tmp_path, md):
    m, ids = md
    po_board = ProcurementOrchestrator("tpl-supply", tmp_path / "data", m)
    d1 = po_board.submit_demand("replenishment", [
        {"product_code": "P001", "qty": 48, "unit": "件"}])
    d2 = po_board.submit_demand("sales-driven", [
        {"product_code": "P001", "qty": 1, "unit": "箱"},
        {"product_code": "P002", "qty": 12, "unit": "件"}])
    agg = po_board.aggregate_demand([d1["ref"], d2["ref"]])
    # 汇总：P001 = 48 件 + 1 箱(24 件) = 3 箱；P002 = 0.5 箱
    lines = {ln["product_code"]: ln for ln in agg["lines"]}
    assert lines["P001"]["qty"] == "3" and lines["P001"]["purchase_unit"] == "箱"
    assert lines["P002"]["qty"] == "0.5"
    po = po_board.propose_purchase_order(agg["ref"], ids["supplier"])
    assert po["status"] == "pending"
    # 未确认不得推送（工作流状态纪律）
    with pytest.raises(TemplateError) as ei:
        po_board.record_push(po["ref"])
    assert "未确认" in ei.value.message
    confirmed = po_board.confirm_purchase_order(po["request_id"])
    assert confirmed["status"] == "confirmed"
    pushed = po_board.record_push(po["ref"], channel="supplier-portal")
    assert pushed["status"] == "pushed"
    assert "连接器" in pushed["note"]  # 推送留痕语义（实际推送经连接器）
    arrival = po_board.record_arrival_notice(po["ref"], [
        {"product_code": "P001", "qty": "3", "unit": "箱"}],
        expected_day="2026-11-10")
    task = po_board.create_inbound_task(arrival["ref"], warehouse="WH-EAST")
    assert task["warehouse"] == "WH-EAST"
    assert "执行归外部 WMS" in task["note"]
    # 全程留痕可回查
    events = po_board._events()
    kinds = [e["record"] for e in events]
    for k in ("demand", "demand_aggregate", "purchase_order", "push",
              "arrival_notice", "inbound_task"):
        assert k in kinds


def test_procurement_frozen_supplier_blocked(tmp_path, md):
    m, ids = md
    po_board = ProcurementOrchestrator("tpl-supply", tmp_path / "data", m)
    d = po_board.submit_demand("replenishment", [
        {"product_code": "P001", "qty": 24, "unit": "件"}])
    agg = po_board.aggregate_demand([d["ref"]])
    m.set_lifecycle(ids["supplier"], "frozen",
                    linkage={"trigger": "cert_expired"})
    m.confirm_request(m.pending_requests()[0]["request_id"])
    with pytest.raises(TemplateError) as ei:
        po_board.propose_purchase_order(agg["ref"], ids["supplier"])
    assert ei.value.code == "MASTER_DATA_STATE"


# ---- 订单编排：信用 fail-closed ----

class FakeCreditKernel:
    """协议内假内核：信用三工具计数可断言（模板逻辑测试，不测内核）。"""

    def __init__(self, limit="1000", ar="200", reserved="100", available="700"):
        self.state = {"limit": limit, "ar_balance": ar,
                      "reserved": reserved, "available": available}
        self.reserve_calls: list[dict] = []
        self.release_calls: list[tuple] = []
        self.reservations: dict[str, dict] = {}
        self.reserve_envelope: dict | None = None
        self._lock = threading.Lock()  # 并发重试测试：镜像内核的单点串行化

    def query_credit(self, customer_id):
        return dict(self.state)

    def list_credit_reservations(self, customer_id=None, include_expired=True):
        return {"data": [dict(r) for r in self.reservations.values()]}

    def reserve_credit(self, customer_id, stable_id, amount, currency,
                       source_ref=None, expires_at=None):
        assert expires_at, "占用必须带失效时点（模板层按单据类型给出）"
        if self.reserve_envelope is not None:
            return dict(self.reserve_envelope)
        # 与真内核同语义：stable_id 幂等，重复占用不二次扣额。
        with self._lock:
            is_new = not any(c["stable_id"] == stable_id
                             for c in self.reserve_calls)
            self.reserve_calls.append({"customer_id": customer_id,
                                       "stable_id": stable_id, "amount": amount,
                                       "currency": currency,
                                       "expires_at": expires_at})
            if not is_new:
                return {"stable_id": stable_id, "status": "existing"}
            from decimal import Decimal
            self.state["reserved"] = str(Decimal(self.state["reserved"])
                                         + Decimal(amount))
            self.state["available"] = str(Decimal(self.state["available"])
                                          - Decimal(amount))
            self.reservations[stable_id] = {
                "stable_id": stable_id, "amount": str(amount),
                "status": "reserved", "expires_at": expires_at}
        return {"stable_id": stable_id, "status": "reserved"}

    def release_credit(self, customer_id, stable_id, released_by="system", reason=None):
        self.release_calls.append({"customer_id": customer_id, "stable_id": stable_id,
                                   "released_by": released_by, "reason": reason})
        if stable_id in self.reservations:
            self.reservations[stable_id]["status"] = "released"
        return {"stable_id": stable_id, "status": "released"}


@pytest.fixture()
def order_board(tmp_path, md):
    m, ids = md
    book = PricingRuleBook("tpl-supply", tmp_path / "data", master=m)
    kernel = FakeCreditKernel(available="150.00")  # 可用 150：够单价 100 单件
    board = OrderOrchestrator("tpl-supply", tmp_path / "data", kernel, m, book)
    return board, kernel, ids


def test_order_credit_insufficient_rejection_explained(tmp_path, order_board):
    board, kernel, ids = order_board
    out = board.accept_order(ids["customer"], [
        {"product_code": "P001", "qty": 2, "unit": "件"}], DAY)  # 2×100=200 > 150
    assert out["accepted"] is False
    assert out["stage"] == "credit_check"
    ex = out["explanation"]
    assert ex["limit"] == "1000" and ex["ar_balance"] == "200"
    assert ex["reserved"] == "100" and ex["available"] == "150"
    assert ex["requested_amount"] == "200"
    assert ex["shortfall"] == "50"
    # fail-closed：不落订单、不占额度
    assert kernel.reserve_calls == []
    assert board.pending_requests() == []


def test_order_accept_confirm_handoff_and_cancel(tmp_path, order_board):
    board, kernel, ids = order_board
    kernel.state.update({"reserved": "0", "available": "300"})
    out = board.accept_order(ids["customer"], [
        {"product_code": "P001", "qty": 1, "unit": "件"},
        {"product_code": "P002", "qty": 1, "unit": "件"}], DAY)  # 100+100=200 ≤ 300
    assert out["accepted"] is True
    assert out["amount_total"] == "200"
    # 信用占用已记账（kernel reserve 调用 + sha1 幂等键）
    assert len(kernel.reserve_calls) == 1
    call = kernel.reserve_calls[0]
    assert call["amount"] == "200" and call["currency"] == "CNY"
    assert len(call["stable_id"]) == 40  # sha1 hex（幂等键）
    # 订单提案 pending：逐行带取价溯源
    assert board.pending_requests()[0]["record"] == "order"
    priced = out["priced_lines"]
    assert all(pl["unit_price"] == "100" for pl in priced)
    confirmed = board.confirm_order(out["request_id"], decided_by="owner")
    assert confirmed["status"] == "confirmed"
    assert confirmed["handoff_ref"].startswith("FH-")  # 履约移交记录
    # 取消：信用回冲经内核 release_credit，且带上"谁取消、凭什么"
    cancelled = board.cancel_order(out["order_ref"], "客户改单")
    assert cancelled["status"] == "cancelled"
    assert kernel.release_calls and kernel.release_calls[0]["stable_id"] == call["stable_id"]
    assert kernel.release_calls[0]["released_by"] == "agent"
    assert "客户改单" in (kernel.release_calls[0]["reason"] or "")


def test_order_base_unit_still_priced_one_to_one(order_board):
    """基本单位下单不受换算影响：1 件 = 100，信用 150 放行。"""
    board, kernel, ids = order_board
    out = board.accept_order(ids["customer"], [
        {"product_code": "P001", "qty": 1, "unit": "件"}], DAY)
    assert out["accepted"] is True and out["amount_total"] == "100"


def test_order_box_unit_priced_in_base_unit_and_credit_gate(order_board):
    """1 箱 = 24 件（rate 24）⇒ 总价 2400；信用 150 必须拒单（旧实现按 100 放行）。"""
    board, kernel, ids = order_board
    out = board.accept_order(ids["customer"], [
        {"product_code": "P001", "qty": 1, "unit": "箱"}], DAY)
    assert out["accepted"] is False and out["stage"] == "credit_check"
    assert out["explanation"]["requested_amount"] == "2400"
    assert out["explanation"]["shortfall"] == "2250"
    assert kernel.reserve_calls == [] and board.pending_requests() == []


def test_order_box_unit_handoff_keeps_ordered_and_converted(order_board):
    """额度足够时：扣 2400、priced/handoff 行同时留原始（1 箱）与换算后（24 件）。"""
    board, kernel, ids = order_board
    kernel.state.update({"reserved": "0", "available": "5000"})
    out = board.accept_order(ids["customer"], [
        {"product_code": "P001", "qty": 1, "unit": "箱"}], DAY)
    assert out["accepted"] is True and out["amount_total"] == "2400"
    line = out["priced_lines"][0]
    assert line["ordered_qty"] == "1" and line["ordered_unit"] == "箱"
    assert line["qty"] == "24" and line["unit"] == "件"
    assert kernel.reserve_calls[0]["amount"] == "2400"
    confirmed = board.confirm_order(out["request_id"], decided_by="owner")
    handoff = next(e for e in board._log.events()
                   if e.get("ref") == confirmed["handoff_ref"])
    hline = handoff["payload"]["lines"][0]
    assert hline["qty"] == "24" and hline["ordered_unit"] == "箱"


def test_order_unknown_unit_rejected(order_board):
    """未知单位 fail-closed（MCP 映射 422），不得静默按 1:1 计价。"""
    board, kernel, ids = order_board
    with pytest.raises(TemplateError) as ei:
        board.accept_order(ids["customer"], [
            {"product_code": "P001", "qty": 1, "unit": "桶"}], DAY)
    assert ei.value.code == "INVALID_ARGUMENT"
    assert ei.value.detail.get("unit") == "桶"
    assert kernel.reserve_calls == [] and board.pending_requests() == []


def test_reserve_credit_error_envelope_fails_closed(order_board):
    """reserve 返回 {ok:false,error} 时不得接单（旧实现 accepted=True）。"""
    board, kernel, ids = order_board
    kernel.state.update({"reserved": "0", "available": "5000"})
    kernel.reserve_envelope = {
        "ok": False,
        "error": {"code": "CREDIT_EXCEEDED", "message": "并发占用失败",
                  "detail": {"available": "0"}}}
    with pytest.raises(TemplateError) as ei:
        board.accept_order(ids["customer"], [
            {"product_code": "P001", "qty": 1, "unit": "件"}], DAY)
    assert ei.value.code == "CREDIT_EXCEEDED"
    assert board.pending_requests() == []
    assert not any(e.get("record") == "order" for e in board._events())


def test_reserve_currency_or_expiry_envelope_is_rejected(order_board):
    """币种不符/到期越界信封 → INVALID_ARGUMENT（REST 422），同样不接单。"""
    board, kernel, ids = order_board
    kernel.state.update({"reserved": "0", "available": "5000"})
    for code in ("INVALID_ARGUMENT",):
        kernel.reserve_envelope = {
            "ok": False,
            "error": {"code": code, "message": "占用币种与额度币种不一致"}}
        with pytest.raises(TemplateError) as ei:
            board.accept_order(ids["customer"], [
                {"product_code": "P001", "qty": 1, "unit": "件"}], DAY)
        assert ei.value.code == "INVALID_ARGUMENT"
        assert board.pending_requests() == []


def test_concurrent_second_reservation_failure_keeps_only_first(order_board):
    """并发第二单 reserve 失败 ⇒ 只有第一单 pending，第二单不接。"""
    board, kernel, ids = order_board
    kernel.state.update({"reserved": "0", "available": "5000"})
    first = board.accept_order(ids["customer"], [
        {"product_code": "P001", "qty": 1, "unit": "件"}], DAY,
        idempotency_key="concurrent-1")
    assert first["accepted"] is True
    kernel.reserve_envelope = {
        "ok": False,
        "error": {"code": "CREDIT_EXCEEDED", "message": "可用额度不足"}}
    with pytest.raises(TemplateError):
        board.accept_order(ids["customer"], [
            {"product_code": "P001", "qty": 1, "unit": "件"}], DAY,
            idempotency_key="concurrent-2")
    orders = [e for e in board._events() if e.get("record") == "order"]
    assert [e["ref"] for e in orders] == [first["order_ref"]]


def test_confirm_refuses_when_reservation_is_gone(order_board):
    """确认前复核：预占缺失（被释放/从未成功）⇒ 拒绝确认。"""
    board, kernel, ids = order_board
    kernel.state.update({"reserved": "0", "available": "5000"})
    out = board.accept_order(ids["customer"], [
        {"product_code": "P001", "qty": 1, "unit": "件"}], DAY)
    kernel.reservations.clear()
    with pytest.raises(TemplateError) as ei:
        board.confirm_order(out["request_id"], decided_by="owner")
    assert ei.value.code == "WORKFLOW_STATE"
    assert "占用不存在" in ei.value.message


def test_order_reservation_outlives_seven_day_slow_approval(order_board):
    """pending 订单的占用不得在 7 天 TTL 到期时被自动释放（旧实现 7 天 ⇒ 红）。"""
    board, kernel, ids = order_board
    kernel.state.update({"reserved": "0", "available": "5000"})
    board.accept_order(ids["customer"], [
        {"product_code": "P001", "qty": 1, "unit": "件"}], DAY)
    expires = datetime.fromisoformat(kernel.reserve_calls[0]["expires_at"])
    assert expires - datetime.now(timezone.utc) > timedelta(days=8)


def test_pending_order_still_holds_credit_on_day_eight(tmp_path, md):
    """A 900 pending 到第 8 天仍占额度 ⇒ B 900 被拒（旧实现 7 天 TTL ⇒ 放行）。"""
    from decimal import Decimal

    class ClockCreditKernel(FakeCreditKernel):
        def __init__(self, now):
            super().__init__(limit="1000", ar="0", reserved="0", available="1000")
            self.now = now

        def query_credit(self, customer_id):
            held = sum(Decimal(r["amount"]) for r in self.reservations.values()
                       if r["status"] == "reserved"
                       and datetime.fromisoformat(r["expires_at"]) > self.now)
            available = Decimal("1000") - held
            return {"limit": "1000", "ar_balance": "0",
                    "reserved": str(held), "available": str(available)}

    m, ids = md
    kernel = ClockCreditKernel(datetime.now(timezone.utc))
    board = OrderOrchestrator(
        "tpl-supply", tmp_path / "data", kernel, m,
        PricingRuleBook("tpl-supply", tmp_path / "data", master=m))
    first = board.accept_order(ids["customer"], [
        {"product_code": "P001", "qty": 9, "unit": "件"}], DAY)  # 900
    assert first["accepted"] is True
    kernel.now += timedelta(days=8)  # 慢审批：订单仍 pending
    second = board.accept_order(ids["customer"], [
        {"product_code": "P001", "qty": 9, "unit": "件"}], DAY)  # 900 > 100
    assert second["accepted"] is False and second["stage"] == "credit_check"
    assert [e["ref"] for e in board._events()
            if e.get("record") == "order"] == [first["order_ref"]]


def test_complete_order_releases_reservation(order_board):
    board, kernel, ids = order_board
    kernel.state.update({"reserved": "0", "available": "5000"})
    out = board.accept_order(ids["customer"], [
        {"product_code": "P001", "qty": 3, "unit": "件"}], DAY)
    board.confirm_order(out["request_id"], decided_by="owner")
    done = board.complete_order(out["order_ref"])
    assert done["status"] == "completed"
    stable = out["credit_reservation"]["stable_id"]
    assert kernel.reservations[stable]["status"] == "released"


def test_partial_fulfillment_releases_and_re_reserves_remainder(order_board):
    """履约 600/900 ⇒ 原占用释放，剩余 300 另行占用。"""
    board, kernel, ids = order_board
    kernel.state.update({"reserved": "0", "available": "5000"})
    out = board.accept_order(ids["customer"], [
        {"product_code": "P001", "qty": 9, "unit": "件"}], DAY)  # 900
    board.confirm_order(out["request_id"], decided_by="owner")
    done = board.complete_order(out["order_ref"], fulfilled_amount="600")
    assert done["residual_reservation"]["amount"] == "300"
    residual = done["residual_reservation"]["stable_id"]
    assert kernel.reservations[residual]["status"] == "reserved"
    assert kernel.reservations[residual]["amount"] == "300"


def test_expired_reservation_of_closed_order_is_released(order_board):
    """已过期的占用在关单时仍走 release（释放允许；活着则靠 90 天窗口不释放）。"""
    board, kernel, ids = order_board
    kernel.state.update({"reserved": "0", "available": "5000"})
    out = board.accept_order(ids["customer"], [
        {"product_code": "P001", "qty": 1, "unit": "件"}], DAY)
    board.confirm_order(out["request_id"], decided_by="owner")
    stable = out["credit_reservation"]["stable_id"]
    kernel.reservations[stable]["status"] = "expired"
    done = board.complete_order(out["order_ref"])
    assert done["status"] == "completed"
    assert kernel.reservations[stable]["status"] == "released"


def test_cancel_order_releases_reservation(order_board):
    board, kernel, ids = order_board
    kernel.state.update({"reserved": "0", "available": "5000"})
    out = board.accept_order(ids["customer"], [
        {"product_code": "P001", "qty": 1, "unit": "件"}], DAY)
    cancelled = board.cancel_order(out["order_ref"], "客户改单")
    assert cancelled["status"] == "cancelled"
    stable = out["credit_reservation"]["stable_id"]
    assert kernel.reservations[stable]["status"] == "released"
    assert kernel.release_calls[-1]["stable_id"] == stable


def test_order_frozen_customer_blocked(tmp_path, order_board):
    board, kernel, ids = order_board
    # 冻结客户（如证照联动建议确认后）
    board._master.set_lifecycle(ids["customer"], "frozen")
    board._master.confirm_request(board._master.pending_requests()[0]["request_id"])
    with pytest.raises(TemplateError) as ei:
        board.accept_order(ids["customer"], [
            {"product_code": "P001", "qty": 1, "unit": "件"}], DAY)
    assert ei.value.code == "MASTER_DATA_STATE"


def test_accept_order_idempotency_key_retry_single_allocation(order_board):
    """同 idempotency_key 重投：返回首单、不追加订单事件、不二次占额。"""
    board, kernel, ids = order_board
    kernel.state.update({"reserved": "0", "available": "300"})
    lines = [{"product_code": "P001", "qty": 1, "unit": "件"}]
    first = board.accept_order(ids["customer"], lines, DAY,
                               idempotency_key="frontend-7f3a")
    second = board.accept_order(ids["customer"], lines, DAY,
                                idempotency_key="frontend-7f3a")
    assert first["accepted"] is True and second["accepted"] is True
    assert first.get("duplicate") is not True
    assert second["duplicate"] is True
    assert first["order_ref"] == second["order_ref"]
    assert (first["credit_reservation"]["stable_id"]
            == second["credit_reservation"]["stable_id"])
    # 只有一张订单事件、额度只扣一次（100 从 300 → 200）
    assert len(board.pending_requests()) == 1
    assert kernel.state["available"] == "200"
    assert kernel.state["reserved"] == "100"


def test_accept_order_idempotency_key_concurrent_single_allocation(order_board):
    """并发重放同一键：内核收到同一 stable_id，落额只发生一次。"""
    board, kernel, ids = order_board
    kernel.state.update({"reserved": "0", "available": "300"})
    lines = [{"product_code": "P001", "qty": 1, "unit": "件"}]
    barrier = threading.Barrier(4)

    def hit(_):
        barrier.wait()
        return board.accept_order(ids["customer"], lines, DAY,
                                  idempotency_key="retry-race-1")

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(hit, range(4)))
    refs = {r["order_ref"] for r in results}
    stables = {r["credit_reservation"]["stable_id"] for r in results}
    assert len(refs) == 1 and len(stables) == 1  # 同一单、同一幂等键
    assert kernel.state["available"] == "200"     # 只扣一次
    assert kernel.state["reserved"] == "100"


def test_accept_order_without_key_warns_non_idempotent(order_board, caplog):
    """向后兼容：无键仍受理，但记 warn 且两次调用单号不同（非幂等）。"""
    import logging
    board, kernel, ids = order_board
    kernel.state.update({"reserved": "0", "available": "300"})
    lines = [{"product_code": "P001", "qty": 1, "unit": "件"}]
    with caplog.at_level(logging.WARNING,
                         logger="fd_erp_vertical_templates.orchestration"):
        a = board.accept_order(ids["customer"], lines, DAY)
        b = board.accept_order(ids["customer"], lines, DAY)
    assert a["order_ref"] != b["order_ref"]
    assert any("idempotency_key" in rec.getMessage() for rec in caplog.records)


# ---- fail-closed / 如实接线：InProcess 对新工具不伪造成功（真内核库）----

def test_inprocess_kernel_new_tools_fail_closed(kernel):
    """credit 模块已交付 → 真实委托（内核校验错误如实透传）；billing 模块已交付 →
    真实委托。未上线的工具（模块不存在）如实 NOT_WIRED —— 两种状态都绝不伪造成功。"""
    import importlib
    try:
        importlib.import_module("fd_erp_ledger_mcp.credit")
        credits_online = True
    except ImportError:
        credits_online = False
    if not credits_online:
        with pytest.raises(TemplateError) as ei:
            kernel.query_credit("C001")
        assert ei.value.code == "NOT_WIRED"
        assert "不伪造成功" in ei.value.message
        with pytest.raises(TemplateError):
            kernel.reserve_credit("C001", "s1", "10", "CNY")
        with pytest.raises(TemplateError):
            kernel.release_credit("C001", "s1")
    # billing 已上线（内核侧 add-supply-chain-vertical 交付）：真实委托
    from fd_erp_ledger_mcp.errors import ErpError
    with pytest.raises(ErpError) as ei:  # 缺 stable_id：内核如实拒绝（不伪造）
        kernel.bill_event({"kind": "storage"})
    assert "stable_id" in ei.value.message


def test_accept_order_unregistered_credit_is_explicit(tmp_path, md):
    """未登记信用额度 → CREDIT_NOT_REGISTERED（不是 INVALID_ARGUMENT）。

    2026-11-08 产上首现：query_credit 回 NOT_FOUND（MCP 形态是错误壳、进程内形态
    抛 ErpError），旧代码下一行 `_dec(None)` 把它报成「信用额度 limit 非法：None」
    —— 看着像调用方参数错，实则运维没登记额度。两种形态都要给同一个可执行错误。
    """
    m, ids = md
    book = PricingRuleBook("tpl-supply", tmp_path / "data", master=m)

    class _NotFoundKernel:
        """MCP 形态：返回 {ok:false,error:{code:NOT_FOUND}} 错误壳。"""

        def query_credit(self, customer_id):
            return {"ok": False, "error": {"code": "NOT_FOUND",
                                           "message": "该客户未登记信用额度"}}

        def reserve_credit(self, *a, **k):  # pragma: no cover - 不该被调用
            raise AssertionError("未登记额度时不得占用信用")

        def release_credit(self, *a, **k):  # pragma: no cover
            raise AssertionError("未登记额度时不得回冲信用")

    for kernel in (_NotFoundKernel(), _RaisingKernel()):
        board = OrderOrchestrator("tpl-supply", tmp_path / "data", kernel, m, book)
        with pytest.raises(TemplateError) as ei:
            board.accept_order(ids["customer"], [
                {"product_code": "P001", "qty": 1, "unit": "件"}], DAY)
        assert ei.value.code == "CREDIT_NOT_REGISTERED"
        assert "未登记信用额度" in ei.value.message
        assert ei.value.detail.get("remedy")
        assert board.pending_requests() == []  # fail-closed：不落订单


class _RaisingKernel:
    """进程内形态：ErpError(NOT_FOUND) 直接抛出。"""

    def query_credit(self, customer_id):
        from fd_erp_vertical_templates.errors import TemplateError
        raise TemplateError("NOT_FOUND", "该客户未登记信用额度")

    def reserve_credit(self, *a, **k):  # pragma: no cover
        raise AssertionError("未登记额度时不得占用信用")

    def release_credit(self, *a, **k):  # pragma: no cover
        raise AssertionError("未登记额度时不得回冲信用")


def test_delivery_feedback_accepts_miniapp_line_shape(tmp_path, md):
    """发货反馈必须吃小程序发的 `{product, qty}`（跨入口形状漂移回归）。

    2026-11-08 产上实测：`pages/sp/delivery-feedback` 提交的是 {product, qty}，
    而模板层只认 product_code → 真前端必 400；单测此前只造 product_code，
    故全绿（单侧测试是伪证）。
    """
    m, ids = md
    from fd_erp_vertical_templates.orchestration import ProcurementOrchestrator
    proc = ProcurementOrchestrator("tpl-supply", tmp_path / "data", m)
    demand = proc.submit_demand("manual", [{"product_code": "P001", "qty": "10",
                                            "unit": "件"}])
    agg = proc.aggregate_demand([demand["ref"]])
    po = proc.propose_purchase_order(agg["ref"], ids["supplier"])
    proc.confirm_purchase_order(po["request_id"])
    proc.record_push(po["ref"], channel="supplier-portal")

    out = proc.record_delivery_feedback(po["ref"], [{"product": "P001", "qty": 10}],
                                        carrier="CARRIER-1", waybill_no="WB-1")
    assert out["lines"][0]["product_code"] == "P001"
    assert out["arrival_ref"]  # 发货反馈自动生成到货预告


def test_inbound_task_accepts_frontend_line_shape(tmp_path, md):
    """入库任务必须吃前端原样存的 {product, qty}，且缺编码如实拒绝。

    2026-11-08：到货预告原样保存客户端载荷（SP 页面集发 {product, qty}），
    而 create_inbound_task 旧实现只读 product_code → **静默存空串**（不报错），
    脏数据要到下游 WMS 对账才暴露。三键兼容 + 缺键 INVALID_ARGUMENT。
    """
    m, ids = md
    from fd_erp_vertical_templates.orchestration import ProcurementOrchestrator
    proc = ProcurementOrchestrator("tpl-supply", tmp_path / "data", m)
    demand = proc.submit_demand("manual", [{"product_code": "P001", "qty": "5",
                                            "unit": "件"}])
    agg = proc.aggregate_demand([demand["ref"]])
    po = proc.propose_purchase_order(agg["ref"], ids["supplier"])
    proc.confirm_purchase_order(po["request_id"])
    proc.record_push(po["ref"], channel="supplier-portal")

    an = proc.record_arrival_notice(po["ref"], [{"product": "P001", "qty": 5}])
    task = proc.create_inbound_task(an["ref"], warehouse="WH-EAST")
    assert task["lines"][0]["product_code"] == "P001"

    bad = proc.record_arrival_notice(po["ref"], [{"qty": 5}])
    with pytest.raises(TemplateError) as ei:
        proc.create_inbound_task(bad["ref"], warehouse="WH-EAST")
    assert ei.value.code == "INVALID_ARGUMENT"


# ---- 零售预付单与收款到账（change establish-ai-native-ecommerce-stack 0.6–0.12）----

CHANNEL = "retail-online"


def _retail_for(code, price="120.00"):
    return {"layer": "retail",
            "scope": {"product_code": code, "channel_id": CHANNEL},
            "price": price, "valid_from": "2026-01-01", "valid_to": "2099-12-31",
            "rate_source": "retail/price-list/v1"}


@pytest.fixture()
def retail_board(tmp_path, md):
    m, _ids = md
    book = PricingRuleBook("tpl-supply", tmp_path / "data", master=m)
    for code, price in (("P001", "120.00"), ("P002", "88.00")):
        book.confirm_rule(book.add_rule(_retail_for(code, price))["request_id"])
    kernel = FakeCreditKernel(available="0", reserved="0", ar="0", limit="0")
    board = OrderOrchestrator("tpl-supply", tmp_path / "data", kernel, m, book)
    return board, kernel, m


SHIP = {"name": "张三", "phone": "13800000000", "address": "示例地址"}


def test_prepaid_order_succeeds_with_zero_credit(retail_board):
    """0.8：租户无任何信用额度时零售预付单仍能受理，且不产生占用行。"""
    board, kernel, _m = retail_board
    out = board.accept_prepaid_order(
        [{"product_code": "P001", "qty": 1}], DAY, channel=CHANNEL, ship_to=SHIP)
    assert out["accepted"] is True
    assert out["settlement_mode"] == "prepaid"
    assert out["amount_total"] == "120"
    assert kernel.reserve_calls == []          # 零占用
    assert kernel.query_credit is not None


def test_prepaid_order_requires_shipping_info(retail_board):
    """0.9：缺收货信息被拒并指名缺项。"""
    board, _k, _m = retail_board
    with pytest.raises(TemplateError) as ei:
        board.accept_prepaid_order(
            [{"product_code": "P001", "qty": 1}], DAY, channel=CHANNEL,
            ship_to={"name": "张三"})          # 缺 phone
    assert "ship_to.phone" in str(ei.value.detail)


def test_prepaid_order_without_retail_price_is_rejected(retail_board):
    """零售层无价即拒——不得回落 B2B 价或基础价。"""
    board, _k, m = retail_board
    req = m.create_entity("product", {"code": "P003", "name": "无零售价品",
                                      "units": [{"unit": "件", "kind": "base",
                                                 "rate": "1"}],
                                      "base_price": "50"})
    m.confirm_request(req["request_id"])
    with pytest.raises(TemplateError) as ei:
        board.accept_prepaid_order(
            [{"product_code": "P003", "qty": 1}], DAY, channel=CHANNEL, ship_to=SHIP)
    assert "无可售零售价" in ei.value.message


def test_record_refund_requires_payment_and_caps_total(retail_board):
    board, _k, _m = retail_board
    out = board.accept_prepaid_order(
        [{"product_code": "P001", "qty": 2}], DAY, channel=CHANNEL, ship_to=SHIP)
    ref = out["order_ref"]
    with pytest.raises(TemplateError) as ei:
        board.record_refund(ref, amount="10", proof_ref="r0")
    assert "未到账" in ei.value.message
    board.record_payment_received(ref, amount="240", proof_ref="bank-p",
                                  idempotency_key="pay-240")
    first = board.record_refund(ref, amount="40", proof_ref="rf-1",
                                idempotency_key="rf-1")
    assert first["duplicate"] is False and first["refunded_total"] == "40"
    dup = board.record_refund(ref, amount="40", proof_ref="rf-1",
                              idempotency_key="rf-1")
    assert dup["duplicate"] is True
    with pytest.raises(TemplateError):
        board.record_refund(ref, amount="300", proof_ref="rf-2",
                            idempotency_key="rf-2")


def test_refund_default_key_allows_same_amount_different_proof(retail_board):
    """缺省键含 proof_ref：同额不同凭据两笔都记；同凭据重放幂等；累计不超到账。"""
    board, _k, _m = retail_board
    out = board.accept_prepaid_order(
        [{"product_code": "P001", "qty": 1}], DAY, channel=CHANNEL, ship_to=SHIP)
    ref = out["order_ref"]
    board.record_payment_received(ref, amount="1000", proof_ref="bank-1000",
                                  idempotency_key="pay-1000")
    a = board.record_refund(ref, amount="300", proof_ref="rf-a")  # 缺省键
    b = board.record_refund(ref, amount="300", proof_ref="rf-b")  # 同额不同凭据
    assert a["duplicate"] is False and b["duplicate"] is False
    assert b["refunded_total"] == "600"
    events = [e for e in board._events() if e.get("record") == "refund_recorded"]
    assert len(events) == 2
    # 同凭据重放：幂等，不新增事件、累计不变
    dup = board.record_refund(ref, amount="300", proof_ref="rf-a")
    assert dup["duplicate"] is True
    assert len([e for e in board._events()
                if e.get("record") == "refund_recorded"]) == 2
    # 再退 700 会让实退 1300 > 已到账 1000 ⇒ 拒绝
    with pytest.raises(TemplateError) as ei:
        board.record_refund(ref, amount="700", proof_ref="rf-c")
    assert "超过已到账" in ei.value.message
    assert ei.value.detail["refunded"] == "600"


def test_refund_exact_paid_total_allowed_then_one_more_rejected(retail_board):
    board, _k, _m = retail_board
    out = board.accept_prepaid_order(
        [{"product_code": "P001", "qty": 1}], DAY, channel=CHANNEL, ship_to=SHIP)
    ref = out["order_ref"]
    board.record_payment_received(ref, amount="100", proof_ref="bank-100",
                                  idempotency_key="pay-100")
    exact = board.record_refund(ref, amount="100", proof_ref="rf-all")
    assert exact["refunded_total"] == "100"
    with pytest.raises(TemplateError):
        board.record_refund(ref, amount="0.01", proof_ref="rf-extra")


def test_cancel_prepaid_order_is_trace_only(retail_board):
    """未付款预付单可取消：不触核信用（预付无占用），重复取消幂等。"""
    board, kernel, _m = retail_board
    out = board.accept_prepaid_order(
        [{"product_code": "P001", "qty": 1}], DAY, channel=CHANNEL, ship_to=SHIP)
    res = board.cancel_prepaid_order(out["order_ref"], "买家反悔")
    assert res["status"] == "cancelled" and res["duplicate"] is False
    assert kernel.reserve_calls == [] and not kernel.release_calls
    again = board.cancel_prepaid_order(out["order_ref"], "重复")
    assert again["duplicate"] is True


def test_cancel_prepaid_refuses_paid_or_confirmed(retail_board):
    board, _k, _m = retail_board
    out = board.accept_prepaid_order(
        [{"product_code": "P001", "qty": 1}], DAY, channel=CHANNEL, ship_to=SHIP)
    board.record_payment_received(out["order_ref"], amount="120",
                                  proof_ref="bank-x", idempotency_key="k1")
    with pytest.raises(TemplateError) as ei:
        board.cancel_prepaid_order(out["order_ref"], "已付款了")
    assert "已到账" in ei.value.message


def test_amend_prepaid_order_reprices_and_supersedes(retail_board):
    board, _k, _m = retail_board
    out = board.accept_prepaid_order(
        [{"product_code": "P001", "qty": 1}], DAY, channel=CHANNEL, ship_to=SHIP)
    ref = out["order_ref"]
    amended = board.amend_prepaid_order(
        ref, [{"product_code": "P002", "qty": 2}], DAY, channel=CHANNEL)
    assert amended["amount_total"] == "176"          # 88 × 2
    latest = board._latest(ref)
    assert latest["event"] == "amended" and latest["status"] == "pending"
    assert latest["payload"]["lines"][0]["product"] == "P002"
    # 确认车道取新行，旧提案已 superseded（预付单到账后才可确认）
    board.record_payment_received(ref, amount="176", proof_ref="bank-amend",
                                  idempotency_key="amend-1")
    assert board.confirm_order(amended["request_id"])["status"] == "confirmed"


def test_amend_refused_after_payment_or_cancel(retail_board):
    board, _k, _m = retail_board
    out = board.accept_prepaid_order(
        [{"product_code": "P001", "qty": 1}], DAY, channel=CHANNEL, ship_to=SHIP)
    ref = out["order_ref"]
    board.record_payment_received(ref, amount="120", proof_ref="bank-a",
                                  idempotency_key="a1")
    with pytest.raises(TemplateError) as ei:
        board.amend_prepaid_order(ref, [{"product_code": "P002", "qty": 1}],
                                  DAY, channel=CHANNEL)
    assert "已到账" in ei.value.message

    out2 = board.accept_prepaid_order(
        [{"product_code": "P001", "qty": 1}], DAY, channel=CHANNEL, ship_to=SHIP)
    board.cancel_prepaid_order(out2["order_ref"], "取消")
    with pytest.raises(TemplateError):
        board.amend_prepaid_order(out2["order_ref"],
                                  [{"product_code": "P002", "qty": 1}],
                                  DAY, channel=CHANNEL)


def test_confirm_prepaid_without_payment_is_blocked(retail_board):
    """0.12：未到账不可确认（确认会放货）。"""
    board, _k, _m = retail_board
    out = board.accept_prepaid_order(
        [{"product_code": "P001", "qty": 1}], DAY, channel=CHANNEL, ship_to=SHIP)
    with pytest.raises(TemplateError) as ei:
        board.confirm_order(out["request_id"])
    assert ei.value.code == "WORKFLOW_STATE"
    assert "尚未到账" in ei.value.message


def test_payment_received_then_confirm(retail_board):
    """0.11 + 0.12：登记到账后可确认；重复登记幂等不新增事件。"""
    board, _k, _m = retail_board
    out = board.accept_prepaid_order(
        [{"product_code": "P001", "qty": 1}], DAY, channel=CHANNEL, ship_to=SHIP)
    pmt = board.record_payment_received(
        out["order_ref"], amount="120", proof_ref="bank-ref-001")
    assert pmt["received"] and not pmt["duplicate"]
    assert pmt["requires_posting"] is False
    again = board.record_payment_received(
        out["order_ref"], amount="120", proof_ref="bank-ref-001")
    assert again["duplicate"] is True
    n_events = sum(1 for e in board._events()
                   if e.get("record") == "payment_received")
    assert n_events == 1
    # 到账后可确认
    confirmed = board.confirm_order(out["request_id"])
    assert confirmed["status"] == "confirmed"
    assert confirmed["handoff_ref"]


def test_same_amount_split_payments_with_distinct_proofs(retail_board):
    """同额两笔不同凭据的到账都必须落账（缺省键含 proof_ref）。"""
    board, _k, _m = retail_board
    out = board.accept_prepaid_order(
        [{"product_code": "P001", "qty": 2}], DAY, channel=CHANNEL, ship_to=SHIP)
    first = board.record_payment_received(
        out["order_ref"], amount="100", proof_ref="wx-1")
    second = board.record_payment_received(
        out["order_ref"], amount="100", proof_ref="ali-1")
    assert first["duplicate"] is False
    assert second["duplicate"] is False
    payments = [e for e in board._events()
                if e.get("record") == "payment_received"]
    assert len(payments) == 2
    assert sum(Decimal(str((e.get("payload") or {}).get("amount")))
               for e in payments) == Decimal("200")
    # 同凭据重放仍幂等
    again = board.record_payment_received(
        out["order_ref"], amount="100", proof_ref="wx-1")
    assert again["duplicate"] is True
    assert len([e for e in board._events()
                if e.get("record") == "payment_received"]) == 2


def test_payment_received_requires_proof_ref(retail_board):
    board, _k, _m = retail_board
    out = board.accept_prepaid_order(
        [{"product_code": "P001", "qty": 1}], DAY, channel=CHANNEL, ship_to=SHIP)
    with pytest.raises(TemplateError) as ei:
        board.record_payment_received(out["order_ref"], amount="120", proof_ref="")
    assert ei.value.code == "INVALID_ARGUMENT"


def test_credit_orders_unchanged_by_prepaid_path(retail_board):
    """0.6：赊销单照旧占用额度——预付路径不改变 B2B 行为。"""
    board, kernel, _m = retail_board
    kernel.state.update({"limit": "5000", "ar_balance": "0",
                         "reserved": "0", "available": "5000"})
    out = board.accept_order(_m.get_entity_code("customer", "C001") if hasattr(_m, "get_entity_code")
                             else _m.find_by_code("customer", "C001")["entity_id"],
                             [{"product_code": "P001", "qty": 1}], DAY)
    assert out["accepted"] is True
    assert len(kernel.reserve_calls) == 1


def test_purchase_order_cannot_self_approve(tmp_path):
    """采购单须独立审批：拟稿人不得自批。"""
    # 复用既有 full_flow 夹具太绕，这里只验审批席与拟稿席相同即拒。
    from fd_erp_vertical_templates.orchestration import ProcurementOrchestrator
    from fd_erp_vertical_templates.masterdata import MasterData
    md = MasterData("tpl-self", tmp_path / "data")
    sid = md.confirm_request(md.create_entity(
        "supplier", {"code": "S1", "name": "供应商"})["request_id"],
        decided_by="owner")["entity_id"]
    md.confirm_request(md.create_entity("product", {
        "code": "P1", "name": "商品", "base_price": "10",
        "units": [{"unit": "件", "kind": "base", "rate": 1},
                  {"unit": "箱", "kind": "purchase", "rate": 10}],
        "supplier_id": sid})["request_id"], decided_by="owner")
    proc = ProcurementOrchestrator("tpl-self", tmp_path / "data", md)
    d = proc.submit_demand("manual", [{"product_code": "P1", "qty": "5"}])
    agg = proc.aggregate_demand([d["ref"]])
    po = proc.propose_purchase_order(agg["ref"], sid, requested_by="agent")
    import pytest
    from fd_erp_vertical_templates.errors import TemplateError
    with pytest.raises(TemplateError) as ei:
        proc.confirm_purchase_order(po["request_id"], decided_by="agent")
    assert "独立审批" in ei.value.message


def test_prepaid_discount_includes_promo_and_coupon(retail_board):
    """discount = 满减 + 券；小计−折扣+运费 == 应付。"""
    board, _k, _m = retail_board
    out = board.accept_prepaid_order(
        [{"product_code": "P001", "qty": 1}], DAY, channel=CHANNEL, ship_to=SHIP,
        promo_rules=[{"id": "p1", "threshold": "100", "reduce": "10"}],
        coupon_rule={"code": "C10", "kind": "percent", "value": "10"},
        shipping_rule={"fee": "8"})
    sub, disc = float(out["subtotal"]), float(out["discount"])
    ship, total = float(out["shipping_fee"]), float(out["amount_total"])
    assert abs((sub - disc + ship) - total) < 1e-6
    promo_d = float((out.get("promo") or {}).get("discount") or 0)
    coupon_d = float((out.get("coupon") or {}).get("discount") or 0)
    assert promo_d > 0 and coupon_d > 0
    assert abs(disc - (promo_d + coupon_d)) < 1e-6


def test_return_reject_then_reapply_then_decide(retail_board):
    """驳回后买家可再申请，且新申请能被正常裁决。"""
    board, _k, _m = retail_board
    out = board.accept_prepaid_order(
        [{"product_code": "P001", "qty": 1}], DAY, channel=CHANNEL, ship_to=SHIP)
    ref = out["order_ref"]
    board.record_payment_received(ref, amount="120", proof_ref="b-1",
                                  idempotency_key="b-1")
    r1 = board.request_return(ref, "坏了", requested_by="buyer")
    d1 = board.decide_return(ref, "rejected", "不符")
    assert d1["duplicate"] is False and d1["state"] == "rejected"
    r2 = board.request_return(ref, "再申请", requested_by="buyer")
    assert r2["duplicate"] is False          # 新申请被受理（不再被旧 pending 挡住）
    d2 = board.decide_return(ref, "approved", "同意")
    assert d2["duplicate"] is False and d2["state"] == "approved"
