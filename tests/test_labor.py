"""门店排班（erp-labor-scheduling）：门店隔离、冲突、留痕、工时算术。"""
from __future__ import annotations

import pytest

from fd_erp_vertical_templates.errors import TemplateError
from fd_erp_vertical_templates.labor import LaborBook


@pytest.fixture()
def book(tmp_path):
    return LaborBook("tpl-rest", tmp_path / "data")


def _shift(book, store="S1", name="早班", start="09:00", end="17:00", cross=False):
    return book.create_shift(store, name, start, end, cross_day=cross)["ref"]


def test_overlapping_assignment_is_rejected(book):
    s1 = _shift(book)
    s2 = book.create_shift("S1", "晚班", "16:00", "22:00")["ref"]
    book.assign("S1", "E1", "2026-11-30", s1)
    with pytest.raises(TemplateError) as ei:
        book.assign("S1", "E1", "2026-11-30", s2)
    assert "冲突" in ei.value.message


def test_cross_day_shift_overlaps_next_morning(book):
    night = _shift(book, name="夜班", start="22:00", end="06:00", cross=True)
    morning = _shift(book, name="早班", start="05:00", end="09:00")
    book.assign("S1", "E1", "2026-11-30", night)
    with pytest.raises(TemplateError):
        book.assign("S1", "E1", "2026-12-01", morning)


def test_store_isolation(book):
    s1 = _shift(book, store="S1")
    s2 = _shift(book, store="S2")
    book.assign("S1", "E1", "2026-11-30", s1)
    assert book.roster("S1")
    assert book.roster("S2") == []
    with pytest.raises(TemplateError):
        book.assign("S2", "E1", "2026-11-30", s1)  # 班次不属于 S2


# ---- fix-labor-revise-conflict：revise 必须重跑 assign 的完整校验链 ----

def test_revise_to_overlapping_shift_is_rejected(book):
    late = _shift(book, name="晚班", start="17:00", end="22:00")
    other = _shift(book, name="另一晚班", start="17:00", end="22:00")
    morning = _shift(book, name="早班", start="09:00", end="17:00")
    row = book.assign("S1", "E1", "2026-11-30", morning)
    book.assign("S1", "E1", "2026-12-01", late)
    with pytest.raises(TemplateError) as ei:
        book.revise(row["ref"], {"shift_ref": other, "date": "2026-12-01"})
    assert "冲突" in ei.value.message


def test_revise_to_other_store_shift_is_rejected(book):
    s1 = _shift(book, store="S1")
    s2 = _shift(book, store="S2", name="S2 早班")
    row = book.assign("S1", "E1", "2026-11-30", s1)
    with pytest.raises(TemplateError) as ei:
        book.revise(row["ref"], {"shift_ref": s2})
    assert "不属于门店" in ei.value.message


def test_revise_to_invalid_date_is_rejected(book):
    s1 = _shift(book)
    row = book.assign("S1", "E1", "2026-11-30", s1)
    with pytest.raises(TemplateError):
        book.revise(row["ref"], {"date": "2026-11-30T00:00:00"})


def test_revise_unknown_field_is_rejected(book):
    s1 = _shift(book)
    row = book.assign("S1", "E1", "2026-11-30", s1)
    with pytest.raises(TemplateError):
        book.revise(row["ref"], {"date": "2026-12-01", "boss": "yes"})


def test_revise_valid_change_without_conflict_succeeds(book):
    morning = _shift(book, name="早班", start="09:00", end="17:00")
    late = _shift(book, name="晚班", start="17:00", end="22:00")
    row = book.assign("S1", "E1", "2026-11-30", morning)
    out = book.revise(row["ref"], {"shift_ref": late}, by="mgr")
    assert out["payload"]["shift_ref"] == late
    assert len(book.roster("S1")) == 1


def test_revise_voided_row_is_rejected(book):
    s1 = _shift(book)
    row = book.assign("S1", "E1", "2026-11-30", s1)
    book.void(row["ref"], "请假")
    with pytest.raises(TemplateError):
        book.revise(row["ref"], {"date": "2026-12-01"})


def test_revision_and_void_leave_trace(book):
    s1 = _shift(book)
    s2 = book.create_shift("S1", "晚班", "17:00", "22:00")["ref"]
    row = book.assign("S1", "E1", "2026-11-30", s1)
    book.revise(row["ref"], {"shift_ref": s2}, by="mgr")
    assert book.roster("S1")[0]["payload"]["shift_ref"] == s2
    book.void(row["ref"], "员工请假")
    assert book.roster("S1") == []
    hist = book.history(row["ref"])
    assert [h["event"] for h in hist] == ["created", "revised", "voided"]
    assert hist[1]["changes"]["shift_ref"]["after"] == s2


def test_hours_are_arithmetic_only(book):
    s1 = _shift(book)  # 8h
    book.assign("S1", "E1", "2026-11-30", s1)
    book.assign("S1", "E1", "2026-12-01", s1)
    out = book.hours("S1", date_from="2026-11-30", date_to="2026-12-01")
    assert out["total_hours"] == 16.0
    assert out["by_staff"]["E1"] == 16.0
    assert "不计算薪资" in out["caliber_note"]


# ---- fix-labor-crossday-shift-validation：cross_day 结束<=开始 + 跨度上限 ----

def test_cross_day_shift_with_end_after_start_is_rejected(book):
    with pytest.raises(TemplateError) as ei:
        book.create_shift("S1", "伪跨天", "09:00", "18:00", cross_day=True)
    assert "跨天" in ei.value.message


def test_cross_day_shift_with_equal_times_is_24h(book):
    ref = book.create_shift("S1", "全天", "00:00", "00:00", cross_day=True)["ref"]
    shift = book.shifts("S1")[0]
    assert shift["payload"]["cross_day"] is True


def test_cross_day_shift_normal_night_is_ok(book):
    ref = book.create_shift("S1", "夜班", "22:00", "06:00", cross_day=True)["ref"]
    assert ref


def test_same_day_shift_end_before_start_still_rejected(book):
    with pytest.raises(TemplateError):
        book.create_shift("S1", "倒置", "18:00", "09:00")


def test_historical_abnormal_cross_day_shift_reports_error(book):
    # 修复前创建的数据（cross_day 且 end>start）：hours 报数据错误而非静默 33h。
    book._append({"record": "shift", "kind": "shift", "ref": "SHIFT-ABN-000001",
                  "event": "created",
                  "payload": {"store": "S1", "name": "伪跨天", "start": "09:00",
                              "end": "18:00", "cross_day": True},
                  "at": "2026-01-01T00:00:00+00:00", "by": "legacy"})
    book._append({"record": "roster", "kind": "roster", "ref": "RST-ABN-000001",
                  "event": "created",
                  "payload": {"store": "S1", "staff": "E1", "date": "2026-11-30",
                              "shift_ref": "SHIFT-ABN-000001"},
                  "at": "2026-01-01T00:00:00+00:00", "by": "legacy"})
    with pytest.raises(TemplateError) as ei:
        book.hours("S1", date_from="2026-11-30", date_to="2026-12-01")
    assert "数据异常" in ei.value.message


# ---- fix-labor-crossday-hours-allocation：工时按自然日窗口交集分摊 ----

def test_hours_counts_cross_day_shift_on_next_day(book):
    night = _shift(book, name="夜班", start="22:00", end="06:00", cross=True)
    book.assign("S1", "E1", "2026-11-30", night)
    out = book.hours("S1", date_from="2026-12-01", date_to="2026-12-01")
    assert out["total_hours"] == 6.0
    assert out["by_staff"]["E1"] == 6.0


def test_hours_counts_cross_day_shift_on_start_day(book):
    night = _shift(book, name="夜班", start="22:00", end="06:00", cross=True)
    book.assign("S1", "E1", "2026-11-30", night)
    out = book.hours("S1", date_from="2026-11-30", date_to="2026-11-30")
    assert out["total_hours"] == 2.0


def test_hours_cross_day_shift_across_month_boundary(book):
    night = _shift(book, name="夜班", start="22:00", end="06:00", cross=True)
    book.assign("S1", "E1", "2026-11-30", night)
    out = book.hours("S1", date_from="2026-11-30", date_to="2026-12-02")
    assert out["total_hours"] == 8.0


def test_hours_total_consistent_with_split_queries(book):
    night = _shift(book, name="夜班", start="22:00", end="06:00", cross=True)
    book.assign("S1", "E1", "2026-11-30", night)
    a = book.hours("S1", date_from="2026-11-30", date_to="2026-11-30")
    b = book.hours("S1", date_from="2026-12-01", date_to="2026-12-01")
    whole = book.hours("S1", date_from="2026-11-30", date_to="2026-12-01")
    assert a["total_hours"] + b["total_hours"] == whole["total_hours"] == 8.0


def test_hours_same_day_shift_unchanged(book):
    s1 = _shift(book)
    book.assign("S1", "E1", "2026-11-30", s1)
    book.assign("S1", "E1", "2026-12-01", s1)
    out = book.hours("S1", date_from="2026-11-30", date_to="2026-12-01")
    assert out["total_hours"] == 16.0


def test_hours_cross_day_shift_excluded_when_outside_window(book):
    night = _shift(book, name="夜班", start="22:00", end="06:00", cross=True)
    book.assign("S1", "E1", "2026-11-30", night)
    out = book.hours("S1", date_from="2026-12-05", date_to="2026-12-06")
    assert out["total_hours"] == 0.0
