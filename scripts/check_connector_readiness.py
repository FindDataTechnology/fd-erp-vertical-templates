#!/usr/bin/env python3
"""CI 连接器健康检查：声明的连接器必须与 connector-status 台账一致。

检查项：
1. 每个模板 connector-pack 里声明的固定 provider 都在 connector-status.json 有记录；
2. capability-matrix 里的 readiness 与台账派生值一致（不得把未接通写成 ready）；
3. 诚实性：台账为 not_connected 时，矩阵 readiness.ready 必须为 false（负向自证）。

本门在「如实上报」时为绿：当前所有连接器 not_connected，矩阵也如实写 ready=false。
若有人把 readiness 手改成 ready=true 或删掉绑定，本门即红。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO))

from fd_erp_vertical_templates.readiness import (  # noqa: E402
    load_status,
    provider_readiness,
)

TEMPLATES = REPO / "templates"

#: 有 readiness 字段的模板（crossborder 走证据式矩阵，不注入 readiness）
READINESS_TEMPLATES = ("hotel-chain",)


def _load(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def check() -> list[str]:
    problems: list[str] = []
    status = load_status()

    # provider -> integration 条目
    integrations = {}
    for item in status.get("integrations") or []:
        integrations.setdefault(item["provider"], []).append(item)

    for pack_path in sorted(TEMPLATES.glob("*/connector-pack/pack.json")):
        template = pack_path.parent.parent.name
        pack = _load(pack_path)
        for binding in pack.get("connector_bindings", []):
            provider = binding.get("provider")
            key = binding.get("key")
            is_role = binding.get("providerRole", False)
            if is_role:
                continue
            if not provider:
                problems.append(f"{template}/{key}: 缺 provider 字段")
                continue
            if provider not in integrations:
                problems.append(
                    f"{template}/{key}: provider {provider} 不在 connector-status.json"
                )

    # 矩阵 readiness 与台账派生值一致（仅对 READINESS_TEMPLATES）
    for matrix_path in sorted(TEMPLATES.glob("*/capability-matrix.json")):
        template = matrix_path.parent.name
        matrix = _load(matrix_path)
        expected = {
            item["provider"]: provider_readiness(item)
            for item in status.get("integrations") or []
            if item["template"] == template
        }
        # 只有在 READINESS_TEMPLATES 里才校验 readiness 字段
        check_readiness = template in READINESS_TEMPLATES
        for platform in matrix.get("platforms", []):
            connector = platform.get("connector")
            if not connector:
                continue
            want = expected.get(connector)
            if not want:
                continue
            for flow_name, cell in platform.get("flows", {}).items():
                r = cell.get("readiness")
                if check_readiness:
                    if not isinstance(r, dict):
                        problems.append(
                            f"{template}/{connector}.{flow_name}: 缺 readiness 字段"
                        )
                        continue
                    # 诚实性：台账 not_connected 时 ready 必须 false
                    if want["state"] != "connected" and r.get("ready") is True:
                        problems.append(
                            f"{template}/{connector}.{flow_name}: 台账 {want['state']} "
                            f"却标 ready=true（虚报接通）"
                        )
                    if r.get("ready") != want["ready"]:
                        problems.append(
                            f"{template}/{connector}.{flow_name}: readiness.ready="
                            f"{r.get('ready')} 与台账派生 {want['ready']} 不一致"
                        )
                else:
                    # 非 readiness 模板：若恰好有 readiness 字段，也做诚实性校验
                    if isinstance(r, dict) and want["state"] != "connected" and r.get("ready") is True:
                        problems.append(
                            f"{template}/{connector}.{flow_name}: 台账 {want['state']} "
                            f"却标 ready=true（虚报接通）"
                        )

    return problems


def main() -> int:
    try:
        problems = check()
    except Exception as e:  # noqa: BLE001
        print(f"FAIL: 连接器健康检查异常：{e}", file=sys.stderr)
        return 1

    if problems:
        print(f"FAIL: 连接器健康检查发现 {len(problems)} 处不一致：", file=sys.stderr)
        for p in problems:
            print(f"  - {p}", file=sys.stderr)
        return 1

    status = load_status()
    n_ready = sum(1 for i in status.get("integrations") or [] if i.get("state") == "connected")
    n_total = len(status.get("integrations") or [])
    print(
        f"OK: 声明连接器与台账一致；接通 {n_ready}/{n_total}"
        "（未接通项在 readiness 中如实标 ready=false）"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())