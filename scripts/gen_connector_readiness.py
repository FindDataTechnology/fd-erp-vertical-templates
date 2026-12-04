#!/usr/bin/env python3
"""为 capability-matrix 注入 readiness（派生自 connector-status.json）。

用法：
  python3 scripts/gen_connector_readiness.py              # 就地重生成
  python3 scripts/gen_connector_readiness.py --check       # 只检查是否同步（CI 用）
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
TEMPLATES = REPO / "templates"
sys.path.insert(0, str(REPO))

from fd_erp_vertical_templates.readiness import (  # noqa: E402
    load_status,
    provider_readiness,
)

#: 需要 readiness 字段的模板（当前只有酒店线有矩阵且处于「全 unmapped」状态；
#: crossborder 走证据式矩阵，不注入 readiness，避免改动 appliance 副本）。
READINESS_TEMPLATES = ("hotel-chain",)


def _templates_with_matrix() -> list[str]:
    return list(READINESS_TEMPLATES)


def _dump(path: Path, body: dict) -> None:
    path.write_text(json.dumps(body, ensure_ascii=False, indent=1) + "\n",
                    encoding="utf-8")


def gen_matrix_readiness(template: str) -> dict:
    """读取矩阵，注入 readiness，返回新矩阵（不写盘）。"""
    matrix_path = REPO / "templates" / template / "capability-matrix.json"
    matrix = json.loads(matrix_path.read_text(encoding="utf-8"))

    status = load_status()
    # provider -> readiness
    readiness_map = {}
    for item in status["integrations"]:
        if item["template"] == template:
            readiness_map[item["provider"]] = provider_readiness(item)

    # 注入到每个 platform 的 flows
    for platform in matrix.get("platforms", []):
        connector = platform.get("connector")
        if not connector:
            continue
        r = readiness_map.get(connector)
        if not r:
            # 该平台无绑定（如 pinduoduo），保留空
            continue
        # 为该平台的每个 flow 都加 readiness
        for flow_name, cell in platform.get("flows", {}).items():
            if not isinstance(cell, dict):
                continue
            cell["readiness"] = {
                "provider": r["provider"],
                "state": r["state"],
                "catalog": r["catalog"],
                "executor_tests": r["executor_tests"],
                "live_state": r["live_state"],
                "ready": r["ready"],
                "missing": r["missing"],
                "reason": r["reason"],
            }
    return matrix


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="gen_connector_readiness")
    ap.add_argument("--check", action="store_true",
                    help="只检查矩阵是否已同步 readiness（不同步退出码 1）")
    ap.add_argument("--template", default="",
                    help="模板目录（缺省处理所有含矩阵的模板）")
    args = ap.parse_args(argv)

    templates = [args.template] if args.template else _templates_with_matrix()
    rc = 0
    for tpl in templates:
        tdir = TEMPLATES / tpl
        matrix_path = tdir / "capability-matrix.json"

        if not matrix_path.is_file():
            print(f"FAIL: 矩阵不存在：{matrix_path}", file=sys.stderr)
            rc = 1
            continue

        new_matrix = gen_matrix_readiness(tpl)

        if args.check:
            current = json.loads(matrix_path.read_text(encoding="utf-8"))
            if current != new_matrix:
                print(f"FAIL: {matrix_path.relative_to(REPO)} 与 readiness 派生结果不一致，"
                      "请重跑 scripts/gen_connector_readiness.py", file=sys.stderr)
                rc = 1
            else:
                print(f"OK: {matrix_path.relative_to(REPO)} readiness 已同步")
            continue

        _dump(matrix_path, new_matrix)
        print(f"已重生成：{matrix_path.relative_to(REPO)}")

    return rc


if __name__ == "__main__":
    raise SystemExit(main())