"""连接器 readiness：把三态证据链（catalog / executor_tests / live）汇总为 per-binding ready/not_wired。

供 template preflight（部署前置检查）与 capability-matrix 注入使用。

三态 → readiness：
- ready: state == connected 且 executor_tests.ok
- not_wired: 任一态缺失（catalog/executor_tests/live），或 live 为 unmeasured/invalid/failed/expired
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parent.parent
STATUS_PATH = REPO / "connector-status.json"


def load_status() -> dict[str, Any]:
    """加载 connector-status.json（由 build_connector_status.py 派生）。"""
    if not STATUS_PATH.is_file():
        raise FileNotFoundError(
            f"connector-status.json 不存在，请先跑 scripts/build_connector_status.py"
        )
    return json.loads(STATUS_PATH.read_text(encoding="utf-8"))


def provider_readiness(item: dict[str, Any]) -> dict[str, Any]:
    """从 connector-status integration 条目派生 readiness 对象。"""
    s = item["states"]
    state = item["state"]  # "connected" | "not_connected"
    catalog_ok = s["catalog"]["ok"]
    tests_ok = s["executor_tests"]["ok"]
    live_state = s["live"]["state"]  # "unmeasured" | "invalid" | "failed" | "expired" | "valid"
    live_ok = live_state == "valid"

    ready = state == "connected" and tests_ok and live_ok

    # 缺失项（与三态派生一致）
    missing = []
    if not catalog_ok:
        missing.append("catalog")
    if not tests_ok:
        missing.append("executor_tests")
    if not live_ok:
        missing.append("live")

    return {
        "provider": item["provider"],
        "binding_keys": item.get("binding_keys", []),
        "state": state,
        "catalog": catalog_ok,
        "executor_tests": tests_ok,
        "live_state": live_state,
        "ready": ready,
        "missing": missing,
        "reason": _reason(item, missing),
    }


def _reason(item: dict[str, Any], missing: list[str]) -> str:
    if missing:
        return f"未就绪：缺 {', '.join(missing)}"
    return "已就绪"


def template_connector_readiness(template: str) -> dict[str, Any]:
    """返回该模板下所有绑定的 readiness 映射 {provider: readiness}。"""
    status = load_status()
    out = {}
    for item in status["integrations"]:
        if item["template"] == template:
            out[item["provider"]] = provider_readiness(item)
    return out


def role_binding_readiness(template: str) -> dict[str, Any]:
    """返回该模板下所有角色绑定的 readiness 映射 {role: readiness}。"""
    status = load_status()
    out = {}
    for item in status["role_bindings"]:
        if template in item["templates"]:
            out[item["role"]] = {
                "role": item["role"],
                "binding_keys": item["binding_keys"],
                "candidates": item["candidates"],
                "install_blocked": item["install_blocked"],
                "reason": item["reason"],
            }
    return out


def template_preflight(template_dir: str | Path) -> list[dict[str, Any]]:
    """部署前置检查：若声明的连接器未 ready，返回违规清单（非空 = 部署受阻）。

    - 对固定 provider：要求 state == connected 且 executor_tests == true
    - 对角色绑定：要求 install_blocked == false（候选集非空）

    这正是「如实报 NOT_WIRED」的负例：当前状态全 not_connected，
    preflight 必须报缺口，而不能因 optional 而静默通过。
    """
    from .manifest import load_template_manifest

    violations: list[dict[str, Any]] = []
    manifest = load_template_manifest(Path(template_dir) / "manifest.json")
    connector_pack = manifest["assets"]["connector_pack"]["path"]
    pack = json.loads((Path(template_dir) / connector_pack).read_text(encoding="utf-8"))

    readiness = template_connector_readiness(Path(template_dir).name)
    roles = role_binding_readiness(Path(template_dir).name)

    # 固定 provider 绑定
    for binding in pack.get("connector_bindings", []):
        provider = binding.get("provider")
        key = binding.get("key")
        is_role = binding.get("providerRole", False)
        optional = binding.get("optional", False)

        if is_role:
            role_info = roles.get(provider)
            if role_info and role_info["install_blocked"]:
                violations.append(
                    {
                        "kind": "role_blocked",
                        "template": Path(template_dir).name,
                        "binding_key": key,
                        "role": provider,
                        "reason": role_info["reason"],
                    }
                )
            continue

        if not provider:
            violations.append(
                {
                    "kind": "missing_provider",
                    "template": Path(template_dir).name,
                    "binding_key": key,
                    "reason": "connector_binding 缺 provider 字段",
                }
            )
            continue

        r = readiness.get(provider)
        if not r:
            violations.append(
                {
                    "kind": "unknown_provider",
                    "template": Path(template_dir).name,
                    "binding_key": key,
                    "provider": provider,
                    "reason": f"connector-status.json 无此 provider：{provider}",
                }
            )
            continue

        if not r["ready"]:
            # 关键：optional 也不豁免——preflight 的职责是如实上报缺口
            violations.append(
                {
                    "kind": "not_wired",
                    "template": Path(template_dir).name,
                    "binding_key": key,
                    "provider": provider,
                    "state": r["state"],
                    "missing": r["missing"],
                    "reason": r["reason"],
                }
            )

    return violations


def main(argv: list[str] | None = None) -> int:
    import argparse
    import sys

    ap = argparse.ArgumentParser(description="连接器 readiness 预检")
    ap.add_argument("template_dir", help="模板目录（如 templates/hotel-chain）")
    ap.add_argument("--json", action="store_true", help="输出 JSON")
    args = ap.parse_args(argv)

    try:
        violations = template_preflight(args.template_dir)
    except FileNotFoundError as e:
        print(f"FAIL: {e}", file=sys.stderr)
        return 1
    except Exception as e:
        print(f"FAIL: preflight 异常：{e}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(violations, ensure_ascii=False, indent=2))
        return 0

    if not violations:
        print(f"OK: {args.template_dir} 所有声明连接器 ready")
        return 0

    print(f"PREFLIGHT BLOCKED: {args.template_dir} 有 {len(violations)} 条缺口")
    for v in violations:
        if v["kind"] == "not_wired":
            print(f"  NOT_WIRED {v['template']}/{v['binding_key']} → {v['provider']} ({v['reason']})")
        elif v["kind"] == "role_blocked":
            print(f"  ROLE_BLOCKED {v['template']}/{v['binding_key']} → role {v['role']} ({v['reason']})")
        else:
            print(f"  {v['kind'].upper()} {v['template']}/{v['binding_key']} → {v.get('provider', v.get('role', '?'))} ({v['reason']})")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())