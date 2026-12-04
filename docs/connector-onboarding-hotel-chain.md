# 酒店连锁对账 · 连接器 BYOK 开通指南

> 对应模板：`templates/hotel-chain` / `connector-pack/pack.json`
> 关联状态：`connector-status.json`（三态证据链），`capability-matrix.json`（readiness 字段）

---

## 核心原则（三行概括）

1. **载体唯一**：OTA/PMS/支付对接全部经萬星连接器（`open-connector-mt`），ERP 侧零自建框架。
2. **BYOK 凭证不出库**：凭证以环境变量 `ERP_BYOK_*` 经连接器运行时注入，移动端/编排层零接触。
3. **未接通如实报 NOT_WIRED**：`connector-status.json` 三态缺一即 `not_connected`，能力矩阵 `readiness.ready=false`；部署前置检查（preflight）会如实上报缺口，不得因 `optional=true` 豁免。

---

## 一、OTA 预订渠道（ota-booking / meituan）

| 项目 | 说明 |
|---|---|
| **Provider** | `meituan`（美团酒旅，唯一已入目录的 OTA） |
| **目录动作** | `query_travel`（仅酒旅查询，无预订/结算读取） |
| **BYOK 环境变量** | `ERP_BYOK_OTA_<渠道>_<店>`（逐店授权，如 `ERP_BYOK_OTA_meituan_h1`） |
| **凭据获取** | 美团商户后台 → 开放平台 → 应用授权 → 获取 `app_key` / `app_secret` / `access_token`（按店铺维度） |
| **fallback** | 未适配渠道：商户后台导出 CSV → 导出文件通道（不以人工补录冒充自动接入） |

**开通步骤**
1. 在 `open-connector-mt` 确认 `meituan` provider 目录存在（`catalog/apps/meituan.json`）。
2. 在连接器控制台为目标门店创建 OTA 绑定，填入 `app_key` / `app_secret` / `access_token`。
3. 设置环境变量 `ERP_BYOK_OTA_meituan_<hotel_id>` 注入运行时。
4. 跑一次 `query_travel` 实测，记录证据到 `connector-live-acceptance.json`（provider=meituan, action=query_travel）。
5. 刷新 `scripts/build_connector_status.py` → `connector-status.json` 三态变 `connected`，矩阵 `readiness.ready=true`。

---

## 二、PMS 房态通道（pms-rooms / apaleo）

| 项目 | 说明 |
|---|---|
| **Provider** | `apaleo`（目录在册，只读房态/预订） |
| **目录动作** | `get_unit` / `get_property` / `count_units`（只读） |
| **BYOK 环境变量** | `ERP_BYOK_PMS_<厂商>_<店>`（如 `ERP_BYOK_PMS_apaleo_h1`） |
| **凭据获取** | apaleo → 账号设置 → API Credentials → 生成 `client_id` / `client_secret` |
| **fallback** | 无 PMS 客户：导出房态快照 CSV → 导出文件通道 |

**开通步骤**
1. 确认 `catalog/apps/apaleo.json` 存在，动作面含 `get_unit`/`get_property`/`count_units`。
2. 连接器控制台创建 PMS 绑定，注入 `client_id` / `client_secret` / `base_url`。
3. 环境变量 `ERP_BYOK_PMS_apaleo_<hotel_id>`。
4. 实测 `get_unit` 读取房态，记证据（provider=apaleo, action=get_unit）。
5. 刷新三态 → `connected`，矩阵 readiness 绿。

---

## 三、收款渠道商户侧（payments-merchant / wechatpay / alipay / unionpay）

> 三渠道框架就绪，live 面以实测为准（未实测不宣称）。

| Provider | 目录动作 | BYOK 环境变量 | 凭据要点 |
|---|---|---|---|
| **wechatpay** | `download_bill`（商户结算单下载） | `ERP_BYOK_PAY_wechatpay` | 商户号、APIv3 证书、APIv3 Key |
| **alipay** | `download_settlement_bill` | `ERP_BYOK_PAY_alipay` | 应用 ID、商户私钥、支付宝公钥、签名类型 RSA2 |
| **unionpay** | `download_settlement_bill` / `query_transaction` | `ERP_BYOK_PAY_unionpay`（custom_credential：商户号+签名证书+验签证书） | 商户号、签名证书、验签证书、前置机配置 |

**开通步骤（通用）**
1. 确认目录 provider 存在（`catalog/apps/wechatpay.json` 等）。
2. 连接器控制台按 provider 要求填凭据（证书/密钥/商户号）。
2. 环境变量 `ERP_BYOK_PAY_<渠道>`。
3. 实测 `download_bill` 下载一天结算单，记证据到 `connector-live-acceptance.json`。
4. 刷新三态 → `connected`，矩阵 readiness 绿。

---

## 四、状态查询与自检

| 命令 | 用途 |
|---|---|
| `python3 -m fd_erp_vertical_templates.readiness templates/hotel-chain` | 部署前置检查（preflight），如实列出所有 NOT_WIRED 缺口 |
| `python3 scripts/build_connector_status.py` | 重新派生三态台账（commit 前必跑） |
| `python3 scripts/gen_connector_readiness.py` | 将 readiness 注入 capability-matrix.json |
| `python3 scripts/check_connector_readiness.py` | CI 健康检查：声明与台账一致、未接通如实 ready=false |

---

## 五、常见误区（避坑指南）

| 误区 | 正确做法 |
|---|---|
| "optional=true 就可以不接" | optional 只影响安装门不阻塞，**preflight 依然会报 NOT_WIRED**，运行时不可用会如实返回 NOT_WIRED |
| "测试用 synthetic adapter 绿了就算接通" | synthetic 仅走内存，**不经过连接器运行时**，不计三态证据；必须实测连接器动作 + 记 live 验收 |
| "手改 capability-matrix.json 把 readiness.ready 改 true" | `check_connector_readiness.py` 会比对台账，虚报即红；必须走三态完整链路 |
| "BYOK 写死在代码/配置文件" | **绝对禁止**；凭证只经环境变量注入连接器运行时，零落库零日志 |

---

## 六、关联文档

- `docs/connector-onboarding-supply-chain.md` —— 供应链线的金蝶/WMS/支付/门户详细立项材料（共享渠道参考）
- `connector-status.json` —— 三态证据链当前快照（`scripts/build_connector_status.py` 派生）
- `templates/hotel-chain/capability-matrix.json` —— 能力矩阵含 `readiness` 字段（`gen_connector_readiness.py` 注入）
- `open-connector-mt/catalog/apps/*.json` —— 连接器目录真源