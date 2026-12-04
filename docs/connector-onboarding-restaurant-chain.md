# 餐饮连锁对账 · 连接器 BYOK 开通指南

> 对应模板：`templates/restaurant-chain` / `connector-pack/pack.json`
> 关联状态：`connector-status.json`（三态证据链）

---

## 核心原则（三行概括）

1. **载体唯一**：POS/支付对接全部经萬星连接器（`open-connector-mt`），ERP 侧零自建框架。
2. **BYOK 凭证不出库**：凭证以环境变量 `ERP_BYOK_*` 经连接器运行时注入，零落库零日志。
3. **未接通如实报 NOT_WIRED**：`connector-status.json` 三态缺一即 `not_connected`；preflight 如实上报缺口，不以 `optional` 豁免。

---

## 一、门店 POS（pos-sales / 角色绑定 pos）

| 项目 | 说明 |
|---|---|
| **Provider** | `pos`（**角色绑定**，`providerRole: true`） |
| **目录现状** | 目录无任何 POS 收银 provider；角色候选集为空 → `install_blocked: true` |
| **选型方式** | 客户在连接器卡片**选定自己实际在用的 POS 厂商**（不预设名单） |
| **BYOK 环境变量** | 视所选厂商而定（`ERP_BYOK_POS_<厂商>_<店>`） |
| **fallback** | 未适配厂商：门店后台导出日结 CSV → 导出文件通道 |

**开通步骤**
1. 客户在连接器控制台选定 POS 系统（如某厂商的开放 API）。
2. 若目录无该厂商 provider，需在 `open-connector-mt` 侧按连接器 SDK 新增（独立 openspec 根立项）。
3. 注入 `ERP_BYOK_POS_<厂商>_<store_id>`。
4. 实测日结数据读取，记证据到 `connector-live-acceptance.json`。
5. 角色候选集更新后 `install_blocked` 变 false，preflight 通过。

---

## 二、收款渠道商户侧（payments-merchant / wechatpay）

| Provider | 目录动作 | BYOK 环境变量 | 凭据要点 |
|---|---|---|---|
| **wechatpay** | `download_bill`（商户结算单下载） | `ERP_BYOK_PAY_wechatpay` | 商户号、APIv3 证书、APIv3 Key |
| 支付宝/美团（商户侧） | 视目录 provider 而定 | `ERP_BYOK_PAY_<渠道>` | 按 provider 要求 |

**开通步骤（通用）**
1. 确认目录 provider 存在（`catalog/apps/wechatpay.json` 等）。
2. 连接器控制台填凭据（证书/密钥/商户号）。
3. 环境变量 `ERP_BYOK_PAY_<渠道>`。
4. 实测 `download_bill` 下载一天结算单，记证据到 `connector-live-acceptance.json`。
5. 刷新三态 → `connected`。

---

## 三、状态查询与自检

| 命令 | 用途 |
|---|---|
| `python3 -m fd_erp_vertical_templates.readiness templates/restaurant-chain` | 部署前置检查（preflight） |
| `python3 scripts/build_connector_status.py` | 重新派生三态台账 |
| `python3 scripts/check_connector_readiness.py` | CI 健康检查 |

---

## 四、常见误区（避坑指南）

| 误区 | 正确做法 |
|---|---|
| "optional=true 就可以不接" | preflight 依然报 NOT_WIRED，运行时如实返回 NOT_WIRED |
| "测试用 synthetic adapter 绿了就算接通" | synthetic 仅走内存，不经过连接器运行时，不计三态证据 |
| "手改三态文件把 not_connected 改 connected" | `build_connector_status.py --check` 会比对派生结果，手改即红 |
| "BYOK 写死在代码" | **绝对禁止**；凭证只经环境变量注入连接器运行时 |

---

## 五、关联文档

- `docs/connector-onboarding-supply-chain.md` —— 支付渠道详细立项材料
- `docs/connector-onboarding-hotel-chain.md` —— 酒店线（支付渠道开通步骤同形）
- `connector-status.json` —— 三态证据链当前快照
- `open-connector-mt/catalog/apps/*.json` —— 连接器目录真源