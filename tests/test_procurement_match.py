"""采购三方匹配（erp-procurement）：只读、逐行差异。"""
from __future__ import annotations

from fd_erp_vertical_templates.procurement_match import three_way_match

PO = [{"product_code": "P1", "qty": "10", "unit_price": "5", "tax_amount": "6.5"}]
RECV = [{"product_code": "P1", "qty": "10"}]
INV = [{"product_code": "P1", "qty": "10", "unit_price": "5", "tax_amount": "6.5"}]


def test_clean_match_has_no_diffs():
    out = three_way_match(PO, RECV, INV)
    assert out["diffs"] == []
    assert out["summary"]["diff_count"] == 0
    assert out["summary"]["line_count"] == 1


def test_over_receipt_and_price_tax_diffs():
    out = three_way_match(PO, [{"product_code": "P1", "qty": "12"}],
                          [{"product_code": "P1", "qty": "12",
                            "unit_price": "6", "tax_amount": "9"}])
    kinds = {d["kind"] for d in out["diffs"]}
    assert kinds == {"quantity", "price", "tax"}


def test_invoice_more_than_received_and_missing_invoice():
    out = three_way_match(PO, [{"product_code": "P1", "qty": "4"}],
                          [{"product_code": "P1", "qty": "6"}])
    assert any(d["kind"] == "quantity" and "发票多于收货" in d["detail"]
               for d in out["diffs"])
    out2 = three_way_match(PO, RECV, [])
    assert any(d["kind"] == "missing_invoice" for d in out2["diffs"])


def test_unexpected_line_and_price_unavailable():
    out = three_way_match([{"product_code": "P1", "qty": "1"}],
                          [{"product_code": "P1", "qty": "1"}],
                          [{"product_code": "P1", "qty": "1", "unit_price": "9"},
                           {"product_code": "P2", "qty": "1", "unit_price": "3"}])
    assert any(d["kind"] == "unexpected_line" and d["product_code"] == "P2"
               for d in out["diffs"])
    assert out["summary"]["price_unavailable"] == 1
    assert not any(d["kind"] == "price" for d in out["diffs"])


# ---- change fix-procurement-three-way-extended-amount：多行同 SKU ----

def test_multiline_same_sku_reports_amount_diff():
    """PO 10×5 vs 发票 5×6+5×5：多付 5 必须报差价。"""
    po = [{"product_code": "P1", "qty": "10", "unit_price": "5"}]
    recv = [{"product_code": "P1", "qty": "10"}]
    inv = [{"product_code": "P1", "qty": "5", "unit_price": "6"},
           {"product_code": "P1", "qty": "5", "unit_price": "5"}]
    out = three_way_match(po, recv, inv)
    price = [d for d in out["diffs"] if d["kind"] == "price"]
    assert len(price) == 1, out["diffs"]
    assert price[0]["delta"] == "5"
    line = out["lines"][0]
    assert line["po_amount"] == "50"
    assert line["invoice_amount"] == "55"


def test_multiline_conclusion_is_order_independent():
    po = [{"product_code": "P1", "qty": "10", "unit_price": "5"}]
    recv = [{"product_code": "P1", "qty": "10"}]
    a = [{"product_code": "P1", "qty": "5", "unit_price": "6"},
         {"product_code": "P1", "qty": "5", "unit_price": "5"}]
    b = list(reversed(a))
    out_a = three_way_match(po, recv, a)
    out_b = three_way_match(po, recv, b)
    assert [d["kind"] for d in out_a["diffs"]] == [d["kind"] for d in out_b["diffs"]]
    assert out_a["summary"]["diff_count"] == out_b["summary"]["diff_count"] == 1


def test_multiline_po_vs_flat_invoice_reports_diff():
    """PO 5×5+5×6=55 vs 发票 10×6=60。"""
    po = [{"product_code": "P1", "qty": "5", "unit_price": "5"},
          {"product_code": "P1", "qty": "5", "unit_price": "6"}]
    recv = [{"product_code": "P1", "qty": "10"}]
    inv = [{"product_code": "P1", "qty": "10", "unit_price": "6"}]
    out = three_way_match(po, recv, inv)
    assert any(d["kind"] == "price" for d in out["diffs"])


def test_multiline_identical_has_no_diff():
    po = [{"product_code": "P1", "qty": "5", "unit_price": "5"},
          {"product_code": "P1", "qty": "5", "unit_price": "6"}]
    recv = [{"product_code": "P1", "qty": "10"}]
    inv = [{"product_code": "P1", "qty": "5", "unit_price": "6"},
           {"product_code": "P1", "qty": "5", "unit_price": "5"}]
    out = three_way_match(po, recv, inv)
    assert out["diffs"] == []


def test_amount_tolerance_is_respected_and_echoed():
    po = [{"product_code": "P1", "qty": "10", "unit_price": "5"}]
    recv = [{"product_code": "P1", "qty": "10"}]
    inv = [{"product_code": "P1", "qty": "10", "unit_price": "5.01"}]
    loose = three_way_match(po, recv, inv, amount_tolerance="0.5")
    assert loose["diffs"] == []
    assert loose["summary"]["amount_tolerance"] == "0.5"
    tight = three_way_match(po, recv, inv, amount_tolerance="0.05")
    assert any(d["kind"] == "price" for d in tight["diffs"])
    assert tight["summary"]["amount_tolerance"] == "0.05"


def test_qty_difference_at_same_price_is_not_reported_as_price_diff():
    """数量多收但单价相同：只报数量，不额外报价差。"""
    po = [{"product_code": "P1", "qty": "10", "unit_price": "5"}]
    recv = [{"product_code": "P1", "qty": "12"}]
    inv = [{"product_code": "P1", "qty": "12", "unit_price": "5"}]
    out = three_way_match(po, recv, inv)
    kinds = {d["kind"] for d in out["diffs"]}
    assert "quantity" in kinds
    assert "price" not in kinds
