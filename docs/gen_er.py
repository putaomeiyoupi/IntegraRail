"""生成实体关系(ER)图 SVG —— 自包含，无外部依赖，浏览器直接打开即可。"""
import os

TABLES = {
    # 用户直连权限：已移除 Role / Permission / RolePermission 三张表与 User.role_id，
    # 权限码数组直接存放在 users.permissions（JSONB），故本域只剩一张表、零关系连线。
    "用户/权限域": [
        ("User", ["id", "username", "permissions(jsonb)", "hashed_password", "is_active"]),
    ],
    "主数据": [
        ("Customer", ["id", "code", "name", "contact", "phone"]),
        ("Supplier", ["id", "code", "name", "contact", "phone"]),
        ("Material", ["id", "code", "name", "spec", "unit", "category"]),
    ],
    "供货域(甲方)": [
        ("SupplyContract", ["id", "contract_no", "customer_id", "sign_date", "status", "created_by"]),
        ("SupplyItem", ["id", "contract_id", "material_id", "planned_qty", "unit_price", "tax_rate", "delivered_qty", "transferred_qty"]),
        ("SupplyShipment", ["id", "contract_id", "item_id", "shipment_no", "qty", "shipment_date"]),
        ("TransferRecord", ["id", "contract_id", "shipment_id", "from_party", "to_party", "qty"]),
        ("SupplyQtyAdjustment", ["id", "item_id", "old_qty", "new_qty", "reason", "adjusted_by"]),
        ("SupplyCollection", ["id", "contract_id", "collection_no", "amount", "collect_date"]),
    ],
    "采购域(供应商)": [
        ("PurchaseContract", ["id", "contract_no", "supplier_id", "sign_date", "status", "created_by"]),
        ("PurchaseItem", ["id", "contract_id", "material_id", "planned_qty", "unit_price", "tax_rate", "ordered_qty", "arrived_qty", "paid_amount"]),
        ("PurchaseOrder", ["id", "contract_id", "item_id", "order_no", "qty", "order_date"]),
        ("PurchaseArrival", ["id", "contract_id", "item_id", "arrival_no", "qty", "arrival_date"]),
        ("PurchasePayment", ["id", "contract_id", "payment_no", "amount", "pay_date", "payee"]),
    ],
    "匹配/追溯": [
        ("SupplyDemandMatch", ["id", "supply_item_id", "purchase_item_id", "supply_shipment_id", "purchase_order_id", "batch_id", "supply_qty", "purchase_qty", "source"]),
        ("PaymentMatch", ["id", "collection_id", "payment_id", "matched_amount"]),
    ],
}

RELS = [
    # User -> Role -> Permission 三跳关系已随去角色化删除（权限内联 users.permissions）
    ("Customer", "SupplyContract", "签署", "||", "o{"),
    ("SupplyContract", "SupplyItem", "含明细", "||", "o{"),
    ("Material", "SupplyItem", "引用", "||", "o{"),
    ("SupplyItem", "SupplyShipment", "下单/到货", "||", "o{"),
    ("SupplyItem", "SupplyQtyAdjustment", "调整", "||", "o{"),
    ("SupplyShipment", "TransferRecord", "移交", "o|", "o{"),
    ("SupplyContract", "SupplyCollection", "收款", "||", "o{"),
    ("Supplier", "PurchaseContract", "签署", "||", "o{"),
    ("PurchaseContract", "PurchaseItem", "含明细", "||", "o{"),
    ("Material", "PurchaseItem", "引用", "||", "o{"),
    ("PurchaseItem", "PurchaseOrder", "下单", "||", "o{"),
    ("PurchaseItem", "PurchaseArrival", "到货", "||", "o{"),
    ("PurchaseContract", "PurchasePayment", "付款", "||", "o{"),
    ("SupplyItem", "SupplyDemandMatch", "对应", "||", "o{"),
    ("PurchaseItem", "SupplyDemandMatch", "对应", "||", "o{"),
    ("SupplyCollection", "PaymentMatch", "冲抵", "||", "o{"),
    ("PurchasePayment", "PaymentMatch", "冲抵", "||", "o{"),
]

BOX_W = 200
HDR_H = 26
ROW_H = 17
GAP_X = 64
GAP_Y = 20
PAD = 24
TITLE_H = 24

# 按分组分配到列（顺序即列序）
group_cols = {g: i for i, g in enumerate(TABLES.keys())}
TABLE_FIELDS = {name: fields for g in TABLES.values() for name, fields in g}

positions = {}
col_x = {}
col_heights = {}
for g, items in TABLES.items():
    c = group_cols[g]
    x = PAD + c * (BOX_W + GAP_X)
    col_x[c] = x
    y = PAD + TITLE_H
    for name, fields in items:
        h = HDR_H + ROW_H * len(fields)
        positions[name] = (x, y, BOX_W, h)
        y += h + GAP_Y
    col_heights[c] = y

W = PAD + len(TABLES) * (BOX_W + GAP_X)
H = max(col_heights.values()) + PAD

def esc(s): return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

svg = [f'<svg xmlns="http://www.w3.org/2000/svg" width="{W}" height="{H}" '
       f'viewBox="0 0 {W} {H}" font-family="Microsoft YaHei, PingFang SC, sans-serif" font-size="12">']
svg.append(f'<rect width="{W}" height="{H}" fill="#ffffff"/>')

# 分组标题
for g, items in TABLES.items():
    c = group_cols[g]
    x = col_x[c]
    svg.append(f'<text x="{x+2}" y="{PAD+16}" font-weight="700" fill="#1d4ed8">{esc(g)}</text>')

def right(name): bx, by, bw, bh = positions[name]; return bx + bw, by + bh / 2
def left(name): bx, by, _, bh = positions[name]; return bx, by + bh / 2
def bottom(name): bx, by, bw, bh = positions[name]; return bx + bw / 2, by + bh

# 关系连线（先画，置于表框下层）
for a, b, label, _, _ in RELS:
    if a not in positions or b not in positions:
        continue
    x1, y1 = right(a)
    x2, y2 = left(b)
    mx = (x1 + x2) / 2
    svg.append(f'<path d="M{x1},{y1} C{mx},{y1} {mx},{y2} {x2},{y2}" fill="none" stroke="#9ca3af" stroke-width="1.1"/>')
    svg.append(f'<circle cx="{x2}" cy="{y2}" r="2.4" fill="#9ca3af"/>')
    svg.append(f'<text x="{mx}" y="{(y1+y2)/2-3}" fill="#6b7280" font-size="10" text-anchor="middle">{esc(label)}</text>')

# 表框（覆盖在线上层）
for name, (bx, by, bw, bh) in positions.items():
    svg.append(f'<rect x="{bx}" y="{by}" width="{bw}" height="{bh}" fill="#ffffff" stroke="#374151" rx="5"/>')
    svg.append(f'<rect x="{bx}" y="{by}" width="{bw}" height="{HDR_H}" fill="#2563eb" rx="5"/>')
    svg.append(f'<rect x="{bx}" y="{by+HDR_H-5}" width="{bw}" height="5" fill="#2563eb"/>')
    svg.append(f'<text x="{bx+8}" y="{by+17}" fill="#ffffff" font-weight="700">{esc(name)}</text>')
    fy = by + HDR_H
    for f in TABLE_FIELDS[name]:
        fy += ROW_H
        pkey = f == "id"
        color = "#1d4ed8" if pkey else "#374151"
        weight = "700" if pkey else "400"
        svg.append(f'<text x="{bx+8}" y="{fy-5}" fill="{color}" font-weight="{weight}">{esc(f)}</text>')

svg.append('</svg>')

out = os.path.join(os.path.dirname(__file__), "er-diagram.svg")
with open(out, "w", encoding="utf-8") as f:
    f.write("\n".join(svg))
print("written", out, "size", W, H)
