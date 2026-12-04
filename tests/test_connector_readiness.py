"""连接器 readiness：preflight 诚实上报 + matrix 同步负例。

验证：
1. 真实 connector-status（全 not_connected）跑 preflight → 必须返回 NOT_WIRED 违规（负例：如实报缺口）
2. 合成 all-connected status 跑 preflight → 必须通过（正例：ready 时绿）
3. gen_connector_readiness 生成的 readiness 与台账派生值一致
"""
from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest

from fd_erp_vertical_templates.readiness import (
    load_status,
    provider_readiness,
    template_preflight,
)


def test_preflight_real_status_reports_not_wired():
    """负例：真实 connector-status 全 not_connected → preflight 必须返回 NOT_WIRED。

    这是「如实报 NOT_WIRED」的负向自证：若 preflight 对未就绪连接器静默通过，
    这条就会红。
    """
    violations = template_preflight("templates/hotel-chain")
    # 当前 5 条 hotel 绑定全是 not_connected
    not_wired = [v for v in violations if v["kind"] == "not_wired"]
    assert len(not_wired) == 5, (
        f"真实状态应产生 5 条 NOT_WIRED，实际 {len(not_wired)}：{not_wired}"
    )
    for v in not_wired:
        assert v["kind"] == "not_wired"
        assert v["state"] == "not_connected"
        assert v["missing"], f"missing 不应为空：{v}"

    # 角色绑定在 hotel-chain 无（只有 hotel 有固定 provider）
    # 确认 optional 也未被豁免：所有 binding 都在违规里
    binding_keys = {v["binding_key"] for v in not_wired}
    assert binding_keys == {
        "ota-booking", "pms-rooms", "payments-merchant",
        "payments-alipay", "payments-unionpay"
    }


def test_preflight_synthetic_all_connected_passes():
    """正例：合成状态把所有 provider 标 connected + executor_tests + live → 通过。

    通过临时替换 STATUS_PATH 实现。这证明 preflight 在「已接通」时绿，
    而非永远红。
    """
    import fd_erp_vertical_templates.readiness as mod

    # 构造连通状态
    synthetic = {
        "integrations": [
            {
                "template": "hotel-chain",
                "binding_keys": ["ota-booking"],
                "external_system": "OTA",
                "provider": "meituan",
                "provider_role": False,
                "optional": True,
                "states": {
                    "catalog": {"ok": True, "evidence": "x"},
                    "executor_tests": {"ok": True, "evidence": "y"},
                    "live": {"ok": True, "state": "valid", "evidence": "z",
                             "accepted_at": "2026-11-01", "revalidate_by": "2027-02-01"},
                },
                "state": "connected",
                "missing": [],
            },
            {
                "template": "hotel-chain",
                "binding_keys": ["pms-rooms"],
                "external_system": "PMS",
                "provider": "apaleo",
                "provider_role": False,
                "optional": True,
                "states": {
                    "catalog": {"ok": True, "evidence": "x"},
                    "executor_tests": {"ok": True, "evidence": "y"},
                    "live": {"ok": True, "state": "valid", "evidence": "z",
                             "accepted_at": "2026-11-01", "revalidate_by": "2027-02-01"},
                },
                "state": "connected",
                "missing": [],
            },
            {
                "template": "hotel-chain",
                "binding_keys": ["payments-merchant"],
                "external_system": "支付",
                "provider": "wechatpay",
                "provider_role": False,
                "optional": True,
                "states": {
                    "catalog": {"ok": True, "evidence": "x"},
                    "executor_tests": {"ok": True, "evidence": "y"},
                    "live": {"ok": True, "state": "valid", "evidence": "z",
                             "accepted_at": "2026-11-01", "revalidate_by": "2027-02-01"},
                },
                "state": "connected",
                "missing": [],
            },
            {
                "template": "hotel-chain",
                "binding_keys": ["payments-alipay"],
                "external_system": "支付宝",
                "provider": "alipay",
                "provider_role": False,
                "optional": True,
                "states": {
                    "catalog": {"ok": True, "evidence": "x"},
                    "executor_tests": {"ok": True, "evidence": "y"},
                    "live": {"ok": True, "state": "valid", "evidence": "z",
                             "accepted_at": "2026-11-01", "revalidate_by": "2027-02-01"},
                },
                "state": "connected",
                "missing": [],
            },
            {
                "template": "hotel-chain",
                "binding_keys": ["payments-unionpay"],
                "external_system": "银联",
                "provider": "unionpay",
                "provider_role": False,
                "optional": True,
                "states": {
                    "catalog": {"ok": True, "evidence": "x"},
                    "executor_tests": {"ok": True, "evidence": "y"},
                    "live": {"ok": True, "state": "valid", "evidence": "z",
                             "accepted_at": "2026-11-01", "revalidate_by": "2027-02-01"},
                },
                "state": "connected",
                "missing": [],
            },
        ],
        "role_bindings": [],
        "planned_surfaces": {"available": False, "count": 0, "by_capability": {}},
        "verdict": {"connected": [], "not_connected": [], "problems": []},
    }

    with tempfile.NamedTemporaryFile(mode="w", suffix=".json", delete=False) as f:
        json.dump(synthetic, f, ensure_ascii=False)
        tmp_path = Path(f.name)

    try:
        original = mod.STATUS_PATH
        mod.STATUS_PATH = tmp_path
        try:
            violations = template_preflight("templates/hotel-chain")
            assert not violations, f"合成连通状态本应通过，却报：{violations}"
        finally:
            mod.STATUS_PATH = original
    finally:
        tmp_path.unlink(missing_ok=True)


def test_provider_readiness_derivation():
    """三态 → readiness 派生口径一致性（负例自证）。"""
    # not_connected 且缺 executor_tests + live
    item = {
        "template": "hotel-chain",
        "provider": "meituan",
        "states": {
            "catalog": {"ok": True, "evidence": "x"},
            "executor_tests": {"ok": False, "evidence": None},
            "live": {"ok": False, "state": "unmeasured", "evidence": None},
        },
        "state": "not_connected",
        "missing": ["executor_tests", "live"],
    }
    r = provider_readiness(item)
    assert r["ready"] is False
    assert r["state"] == "not_connected"
    assert r["catalog"] is True
    assert r["executor_tests"] is False
    assert r["live_state"] == "unmeasured"
    assert set(r["missing"]) == {"executor_tests", "live"}

    # connected 但缺 live → not ready
    item2 = dict(item)
    item2["state"] = "connected"
    item2["states"]["executor_tests"]["ok"] = True
    item2["states"]["live"]["ok"] = False
    item2["states"]["live"]["state"] = "unmeasured"
    item2["missing"] = ["live"]
    r2 = provider_readiness(item2)
    assert r2["ready"] is False
    assert r2["missing"] == ["live"]

    # 三态全绿 → ready
    item3 = dict(item2)
    item3["states"]["live"]["ok"] = True
    item3["states"]["live"]["state"] = "valid"
    item3["missing"] = []
    r3 = provider_readiness(item3)
    assert r3["ready"] is True
    assert r3["missing"] == []


def test_matrix_readiness_matches_derivation():
    """矩阵里的 readiness 与 provider_readiness 派生值一致（防手改虚报）。"""
    from fd_erp_vertical_templates.readiness import load_status

    # 只有 READINESS_TEMPLATES（hotel-chain）有 readiness 字段
    status = load_status()
    for template in ("hotel-chain",):
        matrix_path = Path(__file__).resolve().parent.parent / "templates" / template / "capability-matrix.json"
        if not matrix_path.is_file():
            continue
        matrix = json.loads(matrix_path.read_text(encoding="utf-8"))

        expected = {
            item["provider"]: provider_readiness(item)
            for item in status["integrations"]
            if item["template"] == template
        }

        for platform in matrix.get("platforms", []):
            connector = platform.get("connector")
            if not connector:
                continue
            want = expected.get(connector)
            if not want:
                continue
            for flow_name, cell in platform.get("flows", {}).items():
                r = cell.get("readiness")
                assert isinstance(r, dict), f"{template}/{connector}.{flow_name}: 缺 readiness"
                assert r.get("ready") == want["ready"], (
                    f"{template}/{connector}.{flow_name}: readiness ready={r.get('ready')}"
                    f" vs 派生 {want['ready']}"
                )


def test_gen_readiness_check_is_green():
    """gen_connector_readiness.py --check 当前状态为绿（同步正向）。"""
    import subprocess
    import sys

    repo = Path(__file__).resolve().parent.parent
    result = subprocess.run(
        [sys.executable, "scripts/gen_connector_readiness.py", "--check"],
        cwd=repo, capture_output=True, text=True, env={**__import__("os").environ, "PYTHONPATH": str(repo)}
    )
    assert result.returncode == 0, f"gen --check 红：{result.stdout}\n{result.stderr}"


def test_check_readiness_check_is_green():
    """check_connector_readiness.py 当前状态为绿（同步 + 诚实性）。"""
    import subprocess
    import sys

    repo = Path(__file__).resolve().parent.parent
    result = subprocess.run(
        [sys.executable, "scripts/check_connector_readiness.py"],
        cwd=repo, capture_output=True, text=True, env={**__import__("os").environ, "PYTHONPATH": str(repo)}
    )
    assert result.returncode == 0, f"check 红：{result.stdout}\n{result.stderr}"