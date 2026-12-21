# 使用示例（Usage Examples）

> 面向**开发与联调**：本文档给出 sunshinerose REST API 的实战调用示例与业务全链路演练。
> 完整的接口清单以运行实例的 Swagger `/docs` 与 `/openapi.json` 为准（`/docs` 仅非 production 环境开放）。
> 所有写接口需携带 `Authorization: Bearer <token>`；权限受 `users.permissions` 权限码控制（去角色化）。
>
> 本文示例覆盖：认证、往来单位与物资、供货/采购合同、资金匹配、追溯、权限、附件。
> 仓库管理、调试管理、实物码、物资 BOM、资料库清洗与 MCP 知识库等接口请直接在运行实例的 `/docs` 中查看。

---

## 1. 快速上手：登录并获取令牌

```bash
# 登录（OAuth2 密码模式，form 编码）
curl -s -X POST http://127.0.0.1:8000/auth/login \
  -H "Content-Type: application/x-www-form-urlencoded" \
  -d "username=admin&password=admin123"
```

响应（Token 模型）：

```json
{
  "access_token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...",
  "token_type": "bearer"
}
```

> 💡 调试时把 `access_token` 存进环境变量，后续示例直接引用：

```bash
export TOKEN=<上面的 access_token>
# 之后所有请求加：-H "Authorization: Bearer $TOKEN"
```

### 查看当前用户与权限

```bash
curl -s http://127.0.0.1:8000/auth/me -H "Authorization: Bearer $TOKEN"
```

---

## 2. 往来单位（客户 / 供应商 / 物资）

### 新建客户

```bash
curl -s -X POST http://127.0.0.1:8000/customers \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{
    "name": "某大型集团股份有限公司",
    "contact": "张经理",
    "phone": "13800000000",
    "address": "上海市浦东新区"
  }'
```

### 新建物资（物料）

```bash
curl -s -X POST http://127.0.0.1:8000/materials \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{
    "code": "M-001",
    "name": "工业交换机",
    "brand": "某知名品牌",
    "spec": "48口千兆",
    "unit": "台"
  }'
```

---

## 3. 供货合同（面向甲方 / 客户）全链路

> 业务链路：**建合同 → 加明细 → 下单 → 到货 → 移交 → 收款**。

### 3.1 新建供货合同（带明细，一次性）

```bash
curl -s -X POST http://127.0.0.1:8000/supply-contracts \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{
    "customer_id": 1,
    "sign_date": "2026-09-01",
    "effective_date": "2026-09-01",
    "expiry_date": "2027-08-31",
    "status": "draft",
    "tax_rate": 0.13,
    "external_no": "XQ-2026-001",
    "items": [
      {
        "material_id": 1,
        "name": "工业交换机",
        "spec": "48口千兆",
        "unit": "台",
        "planned_qty": 10,
        "unit_price": 5000,
        "tax_rate": 0.13
      }
    ]
  }'
```

> ⚠️ 字段语义（后端铁律，勿误传）：
> - **不传 `contract_no`**：合同编号由服务端自动分配（`SC-` 前缀，最小未用号 + 回收）。
> - **不传** `delivered_qty` / `arrived_qty` / `received_amount` 等累计列：只读，由单据流原子累加。
> - 明细级 `tax_rate` 可覆盖合同税率；合同总额由 `数量 × 单价 ×(1+税率)` **实时计算**，不冗余存储。

响应摘录（`SupplyContractRead`）：

```json
{
  "id": 1,
  "contract_no": "SC-001",
  "customer_name": "某大型集团股份有限公司",
  "total_amount": 56500.0,
  "items": [
    {
      "id": 1,
      "material_code": "M-001",
      "planned_qty": 10,
      "unit_price": 5000,
      "tax_rate": 0.13,
      "line_amount": 56500.0,
      "delivered_qty": 0,
      "arrived_qty": 0,
      "transferred_qty": 0,
      "priced_qty": 0,
      "received_amount": 0
    }
  ]
}
```

### 3.2 追加明细

```bash
curl -s -X POST http://127.0.0.1:8000/supply-contracts/1/items \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{
    "material_id": 2,
    "name": "防火墙",
    "unit": "台",
    "planned_qty": 2,
    "unit_price": 12000,
    "tax_rate": 0.13
  }'
```

### 3.3 数量调整（带审计日志）

```bash
curl -s -X POST http://127.0.0.1:8000/supply-contracts/items/1/adjust \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{
    "new_qty": 12,
    "reason": "甲方增购2台"
  }'
```

查看调整历史：

```bash
curl -s http://127.0.0.1:8000/supply-contracts/items/1/adjustments \
  -H "Authorization: Bearer $TOKEN"
```

### 3.4 下单（供货 → 自动生成 SO- 单号）

```bash
curl -s -X POST http://127.0.0.1:8000/supply-contracts/1/shipments \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{
    "item_id": 1,
    "qty": 5,
    "shipment_date": "2026-09-03",
    "receiver": "张经理",
    "kind": "order"
  }'
```

> 🔗 **联动**：若传 `purchase_item_id`（对应某采购明细），后端会**联动创建采购下单**
> （写入 `PurchaseOrder.supply_shipment_id`），并可用 `expected_date` 指定联动采购单预计到货日期。

### 3.5 到货（SA- 单号；须关联下单单号）

```bash
# 先查该物资可关联的下单单号（含剩余未到货量）
curl -s http://127.0.0.1:8000/supply-contracts/1/orders -H "Authorization: Bearer $TOKEN"

curl -s -X POST http://127.0.0.1:8000/supply-contracts/1/shipments \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{
    "item_id": 1,
    "qty": 5,
    "shipment_date": "2026-09-10",
    "kind": "arrive",
    "order_no": "SO-001",
    "serial_numbers": "SN-A001\nSN-A002\nSN-A003\nSN-A004\nSN-A005"
  }'
```

> 到货数量不得超过该下单单号的剩余未到货量（`SSR_CAND_SCOPE` / 余量校验默认开启）。

### 3.6 移交记录（TR- 单号，关联到货单）

```bash
# 先查可移交的到货单（含剩余可移交量）
curl -s http://127.0.0.1:8000/supply-contracts/1/arrivals-for-transfer -H "Authorization: Bearer $TOKEN"

curl -s -X POST http://127.0.0.1:8000/supply-contracts/1/transfers \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{
    "shipment_id": 2,
    "from_party": "本公司仓库",
    "to_party": "甲方现场机房",
    "qty": 5,
    "transfer_date": "2026-09-12",
    "handler": "王工",
    "serial_numbers": "SN-A001\nSN-A002\nSN-A003\nSN-A004\nSN-A005"
  }'
```

### 3.7 甲方收款（计价 / 回款）

```bash
curl -s -X POST http://127.0.0.1:8000/supply-contracts/1/collections \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{
    "item_id": 1,
    "amount": 50000,
    "collection_date": "2026-09-20",
    "remark": "首期回款"
  }'
```

> 支持提交计价申请：`POST /supply-contracts/{cid}/pricing-applies`（金额与明细对照，走审批流）。

---

## 4. 采购合同（面向供应商）全链路

> 业务链路：**建合同 → 加明细 → 下单 → 到货 → 付款**。

### 4.1 新建采购合同

```bash
curl -s -X POST http://127.0.0.1:8000/purchase-contracts \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{
    "supplier_id": 1,
    "sign_date": "2026-09-01",
    "status": "draft",
    "tax_rate": 0.13,
    "items": [
      {
        "material_id": 1,
        "name": "工业交换机",
        "unit": "台",
        "planned_qty": 10,
        "unit_price": 4200,
        "tax_rate": 0.13
      }
    ]
  }'
```

> ⚠️ 采购明细**已取消四级分类**（`cate1~4` 字段已从采购侧移除；继续传会被静默丢弃，属有意向后兼容）。

### 4.2 采购下单（PO- 单号）

```bash
curl -s -X POST http://127.0.0.1:8000/purchase-contracts/1/orders \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{
    "item_id": 1,
    "qty": 10,
    "order_date": "2026-09-02",
    "expected_date": "2026-09-08"
  }'
```

### 4.3 到货（AR- 单号）

```bash
curl -s -X POST http://127.0.0.1:8000/purchase-contracts/1/arrivals \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{
    "item_id": 1,
    "qty": 10,
    "arrival_date": "2026-09-08",
    "order_no": "PO-001"
  }'
```

### 4.4 供应商付款

```bash
curl -s -X POST http://127.0.0.1:8000/purchase-contracts/1/payments \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{
    "item_id": 1,
    "amount": 47460,
    "payment_date": "2026-09-15"
  }'
```

### 4.5 下单候选采购明细（关键接口）

供货下单时按物资筛选「可选的采购明细」（**必传 `material_id` + `supply_contract_id`**）：

```bash
curl -s "http://127.0.0.1:8000/purchase-contracts/candidate-items?material_id=1&supply_contract_id=1" \
  -H "Authorization: Bearer $TOKEN"
```

> 行为约束（`SSR_CAND_SCOPE` 默认开启）：
> - 缺 `supply_contract_id` → 400；供货合同不存在 → 404；
> - `material_id` 不属于该供货合同 → 400（堵死枚举面）；
> - `closed` / `completed` 采购合同被剔除；余量 `<= 0` 的明细不返回。

---

## 5. 下单联动、资金匹配、追溯与看板

### 5.1 供货下单 → 采购下单联动

供货下单时传入 `purchase_item_id`（对应某采购合同的明细），后端会联动创建采购下单（`PurchaseOrder.supply_shipment_id`）；
采购到货（`POST /purchase-contracts/{cid}/arrivals`）会**同事务反推**对应的供货到货，不需要再单独维护匹配数据。

> 旧的供需匹配表、`/matches` 端点与前端页签已被删除（2026-11-11）；现行业务链路是「下单联动 + 采购到货反推供货到货」。

### 5.2 资金匹配（收款冲付款）

```bash
# 自动按资金匹配（只填充未匹配金额）
curl -s -X POST http://127.0.0.1:8000/payment-matches/auto \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{}'
```

### 5.3 单条物资追溯（物资 + 资金双向链）

```bash
curl -s http://127.0.0.1:8000/traceability/supply-item/1 -H "Authorization: Bearer $TOKEN"
curl -s http://127.0.0.1:8000/traceability/purchase-item/1 -H "Authorization: Bearer $TOKEN"
```

### 5.4 全局看板

```bash
curl -s http://127.0.0.1:8000/dashboard -H "Authorization: Bearer $TOKEN"
```

> 看板数字按合同级 read 权限过滤；金额统计遵循「展示层勿自行累加」铁律（`rounding_adj` / `reconcile_rounding` 已守恒）。

---

## 6. 权限管理（管理员）

### 6.1 查看权限码字典

```bash
curl -s http://127.0.0.1:8000/permissions -H "Authorization: Bearer $TOKEN"
```

返回 `[{code, label, group}, ...]`——前端渲染权限矩阵用，**权限字典动态下发，前端零硬编码**。

### 6.2 新建用户并赋权

```bash
curl -s -X POST http://127.0.0.1:8000/users \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{
    "username": "zhangsan",
    "full_name": "张三",
    "password": "zhangsan123",
    "permissions": ["supply:read", "supply:write", "party:read"]
  }'
```

> ⚠️ 改用户权限走 **PATCH /users/{id}**，`permissions` 语义是**整体替换**（非增量合并）；
> 改密走 `POST /users/{id}/reset-password`（管理员）或 `POST /auth/change-password`（本人）。

### 6.3 合同级权限（ACL：用户 × 合同）

```bash
# 示例：授予用户 2 对合同 1 的读权限
curl -s -X POST http://127.0.0.1:8000/contract-permissions \
  -H "Authorization: Bearer $TOKEN" -H "Content-Type: application/json" \
  -d '{
    "user_id": 2,
    "contract_type": "supply",
    "contract_id": 1,
    "read": true
  }'
```

> 完整 ACL 语义（grant / deny 叠加、审计）见下文示例。

---

## 7. 附件上传与下载

```bash
# 上传（multipart）
curl -s -X POST http://127.0.0.1:8000/attachments \
  -H "Authorization: Bearer $TOKEN" \
  -F "file=@/path/to/合同扫描件.pdf" \
  -F "owner_type=supply_contract" -F "owner_id=1"

# 下载（<img>/<a> 无法带 Authorization 头，可用 ?token= 查询参数）
curl -s "http://127.0.0.1:8000/uploads/attachments/library/1/xxx.pdf?token=$TOKEN" -o 合同扫描件.pdf
```

> `/uploads` 需登录 + 附件归属校验（`_ensure_attachment_access`），堵死 IDOR。

---

## 8. 错误格式与状态码约定

统一错误格式（前端/小程序可统一拦截）：

```json
{ "detail": "错误描述" }
```

| 状态码 | 场景 |
|--------|------|
| 400 | 业务校验失败（如单号冲突、余量不足、越界 material_id） |
| 401 | 未登录 / 令牌失效 |
| 403 | 无权限（权限码不足 / ACL deny） |
| 404 | 资源不存在 |
| 422 | 输入越界（PG class 22，已翻译为通用文案，**不泄露表结构**） |
| 503 | 数据库暂不可用：语句超时 `57014`（文案写明上限秒数）或连接类 `08006`·`08003`·`08001`·`57P01`·`57P03` —— **稍后重试可能成功**，不是输入问题 |
| 500 | 服务器内部错误（统一 JSON，不泄堆栈） |

> ⚠️ 500 无日志 ≠ 异常没发生：`app/exception_handlers.py` 的 `DBAPIError` handler 对未列入分派的类 `raise exc` 重抛，
> 排查先看具体 handler 是否 re-raise。⚠️ **503 那两档相反：一定留日志**
> （带 request_id / path / sqlstate），所以「用户报超时」可直接按 request_id 反查。

---

## 9. 微信小程序对接

小程序（或任何第三方客户端）只需三步：

1. `POST /auth/login` 获取 JWT；
2. 后续请求携带 `Authorization: Bearer <token>`；
3. 按本文档与运行实例的 Swagger `/docs` 调用 JSON API。

已做的对接预留：

- 纯 JSON / REST，无服务端渲染依赖；
- 统一错误格式 `{"detail": ...}`；
- 分页/过滤参数标准化；
- 金额、数量为数值类型，日期为 `YYYY-MM-DD` 字符串。

建议小程序 `API_BASE_URL` 指向公网地址（Nginx + HTTPS 反向代理，`部署到云指南.md` 有完整配置）。

---

## 10. 演示数据一键重建

```bash
# 建表 + 5 个内置演示账号（幂等，不清数据）
python -m app.seed

# 额外注入演示主数据（客户/供应商/物资）+ 业务全链路（合同/下单/匹配/收付款）—— 轻量档
python -m app.seed --demo-light

# 灌入 dev 库现状快照（fixtures/demo_snapshot/，私有/开发环境用）
# ⚠️ `fixtures/` 只存在于开发仓与私有镜像：公开仓库、公开镜像不含该目录，
#    公开环境请用上面的 `--demo-light`；私有镜像内可执行：
#      docker exec <容器名> python -m app.seed --demo
python -m app.seed --demo

# 数据库 schema 漂移时：彻底重建（开发/演示库，正式库慎用！）
# psql -U postgres -c "DROP SCHEMA public CASCADE; CREATE SCHEMA public;"
# python -m alembic upgrade head
# python -m app.seed --demo
```

| 演示账号 | 密码 | 权限范围 |
|----------|------|----------|
| `admin` | `admin123` | 全部权限 + 用户与权限管理 |
| `demo1` | `demo1123` | 供货合同读写（含收款）、调试台账读写、仓库只读 |
| `demo2` | `demo2123` | 采购合同读写（含付款）、往来单位只读、资金匹配 |
| `demo3` | `demo3123` | 供货/采购合同只读、资金匹配（无往来/物资库） |
| `demo4` | `demo4123` | 全模块只读 |

---

## 11. 常见问题（FAQ）

| 问题 | 排查 |
|------|------|
| 登录报 401 | 确认密码正确；`/auth/login` 是 **form 编码**（`Content-Type: application/x-www-form-urlencoded`），不是 JSON |
| 建合同报「单号冲突，请重试」 | 编号并发碰撞，重试即可（兜底已转 400 不再 500）；并发高时确认 `SO/SA/TR/PO/AR` 行锁生效 |
| 到货报「超过未到货量」 | 到货数量不得超过下单单号剩余量；先查 `/supply-contracts/{cid}/orders` 看 remaining |
| `/api/*` 返回 500 但日志无异常 | 见 §8 红字：检查 handler 是否 re-raise |
| 浏览器改了 JS 不生效 | **Ctrl+Shift+R** 硬刷新（`/ui` 已 no-cache） |
| 小程序连不上后端 | `config.js` 的 `API_BASE_URL`；生产需 HTTPS 且微信后台加 request 合法域名 |
| 测试跑一半「用例消失」 | Windows + Playwright 的 teardown 崩溃坑（见 `CONTRIBUTING.md` §5.2） |