"""MCP 仓库 / 资产域字段白名单（PLAN WP6 · 从 `app/mcp/fields.py` 拆出，控 800 行门禁）。

`build_fields(username)` 返回「表名 → {输出字段: 源列字符串 / 解析函数}」字典，
由 `fields.py` 在模块末尾 `FIELDS.update(build_fields(_username))` 合并进唯一 `FIELDS`。
解析函数（`_ref_attr` / `_avg_cost` / `_assembly_type` / `_material_attr`）与 `username`
均与 `fields.py` 同口径（用户外键 → username），不另立第二套。

规则同 `fields.py`：字符串项必须是该表模型列（守卫逐表断言）；派生字段走解析函数。
"""
from __future__ import annotations

from typing import Any, Callable, Mapping

Resolver = Callable[[Any, Mapping[str, Any]], Any]


def _ref_attr(lookups_key: str, fk_attr: str, attr: str) -> Resolver:
    """通用外键解析：``obj.<fk_attr>`` → ``lookups[lookups_key][id].<attr>``（对象映射）。

    用于仓库/资产域：warehouses / locations / customers / suppliers / project_nodes /
    assets / supply_contracts / purchase_contracts 等 ORM 对象装载结果。
    用户映射是 ``{id: username}``（字符串）→ 用传入的 ``username``。
    """
    def _resolve(obj: Any, lk: Mapping[str, Any]) -> Any:
        rid = getattr(obj, fk_attr, None)
        if rid is None:
            return None
        ref = lk.get(lookups_key, {}).get(rid)
        return getattr(ref, attr, None) if ref is not None else None
    return _resolve


def _avg_cost(obj: Any, lk: Mapping[str, Any]) -> Any:
    """库存余额均价 = amount / qty（派生，不落库；qty=0 时 0 —— 对齐 warehouse_movement.avg_cost）。"""
    qty = obj.qty or 0
    return (obj.amount / qty) if qty else 0


def _assembly_type(obj: Any, lk: Mapping[str, Any]) -> Any:
    """``AssemblyOrder.type`` 的 ORM 属性名是 ``assembly_type``（列名仍为 ``type``）→ 输出 ``type``。"""
    return getattr(obj, "assembly_type", None)


def _material_attr(attr: str) -> Resolver:
    """``material_id`` → lookups["materials"][id].<attr>（与 fields.py 同名助手同口径）。"""
    return _ref_attr("materials", "material_id", attr)


# ---------------------------------------------------------------------------
# 库存余额 / 预留
# ---------------------------------------------------------------------------
def _stock_fields(username: Callable[[str], Resolver]) -> dict[str, dict[str, Any]]:
    return {
        "stock_balances": {
            "id": "id",
            "warehouse_id": "warehouse_id",
            "warehouse_code": _ref_attr("warehouses", "warehouse_id", "code"),
            "warehouse_name": _ref_attr("warehouses", "warehouse_id", "name"),
            "owner_type": _ref_attr("warehouses", "warehouse_id", "owner_type"),
            "owner_name": _ref_attr("warehouses", "warehouse_id", "owner_name"),
            "is_virtual": _ref_attr("warehouses", "warehouse_id", "is_virtual"),
            "location_id": "location_id",
            "location_code": _ref_attr("locations", "location_id", "code"),
            "location_name": _ref_attr("locations", "location_id", "name"),
            "material_id": "material_id",
            "material_code": _material_attr("code"),
            "material_name": _material_attr("name"),
            "spec": _material_attr("spec"),
            "unit": _material_attr("unit"),
            "tracking_mode": _material_attr("tracking_mode"),
            "qty": "qty",
            "amount": "amount",
            "avg_cost": _avg_cost,
            "updated_at": "updated_at",
        },
        "stock_reservations": {
            "id": "id",
            "material_id": "material_id",
            "material_code": _material_attr("code"),
            "material_name": _material_attr("name"),
            "warehouse_id": "warehouse_id",
            "warehouse_name": _ref_attr("warehouses", "warehouse_id", "name"),
            "supply_item_id": "supply_item_id",
            "supply_shipment_id": "supply_shipment_id",
            "qty": "qty",
            "status": "status",
            "consumed_transfer_id": "consumed_transfer_id",
            "created_by_name": username("created_by"),
            "created_at": "created_at",
            "updated_at": "updated_at",
        },
    }


# ---------------------------------------------------------------------------
# 入库单
# ---------------------------------------------------------------------------
def _inbound_fields(username: Callable[[str], Resolver]) -> dict[str, dict[str, Any]]:
    return {
        "wh_inbound_orders": {
            "id": "id",
            "order_no": "order_no",
            "biz_type": "biz_type",
            "status": "status",
            "warehouse_id": "warehouse_id",
            "warehouse_name": _ref_attr("warehouses", "warehouse_id", "name"),
            "source_type": "source_type",
            "source_id": "source_id",
            "source_no": "source_no",
            "supplier_id": "supplier_id",
            "supplier_name": _ref_attr("suppliers", "supplier_id", "name"),
            "total_qty": "total_qty",
            "total_amount": "total_amount",
            "applicant_name": username("applicant_id"),
            "posted_by_name": username("posted_by"),
            "posted_at": "posted_at",
            "voided_at": "voided_at",
            "void_reason": "void_reason",
            "remark": "remark",
            "created_by_name": username("created_by"),
            "created_at": "created_at",
            "updated_at": "updated_at",
        },
        "wh_inbound_items": {
            "id": "id",
            "order_id": "order_id",
            "row_no": "row_no",
            "material_id": "material_id",
            "material_code": _material_attr("code"),
            "material_name": _material_attr("name"),
            "spec": _material_attr("spec"),
            "unit": _material_attr("unit"),
            "location_id": "location_id",
            "location_name": _ref_attr("locations", "location_id", "name"),
            "qty": "qty",
            "unit_price": "unit_price",
            "amount": "amount",
            "remark": "remark",
        },
    }


# ---------------------------------------------------------------------------
# 出库单
# ---------------------------------------------------------------------------
def _outbound_fields(username: Callable[[str], Resolver]) -> dict[str, dict[str, Any]]:
    return {
        "wh_outbound_orders": {
            "id": "id",
            "order_no": "order_no",
            "biz_type": "biz_type",
            "status": "status",
            "warehouse_id": "warehouse_id",
            "warehouse_name": _ref_attr("warehouses", "warehouse_id", "name"),
            "recipient": "recipient",
            "project_node_id": "project_node_id",
            "project_node_name": _ref_attr("project_nodes", "project_node_id", "name"),
            "source_type": "source_type",
            "source_id": "source_id",
            "source_no": "source_no",
            "delivery_address": "delivery_address",
            "to_customer_id": "to_customer_id",
            "to_customer_name": _ref_attr("customers", "to_customer_id", "name"),
            "total_qty": "total_qty",
            "total_amount": "total_amount",
            "applicant_name": username("applicant_id"),
            "posted_by_name": username("posted_by"),
            "posted_at": "posted_at",
            "voided_at": "voided_at",
            "void_reason": "void_reason",
            "remark": "remark",
            "created_by_name": username("created_by"),
            "created_at": "created_at",
            "updated_at": "updated_at",
        },
        "wh_outbound_items": {
            "id": "id",
            "order_id": "order_id",
            "row_no": "row_no",
            "material_id": "material_id",
            "material_code": _material_attr("code"),
            "material_name": _material_attr("name"),
            "spec": _material_attr("spec"),
            "unit": _material_attr("unit"),
            "location_id": "location_id",
            "location_name": _ref_attr("locations", "location_id", "name"),
            "qty": "qty",
            "unit_cost": "unit_cost",
            "amount": "amount",
            "remark": "remark",
        },
    }


# ---------------------------------------------------------------------------
# 调拨 / 移动单
# ---------------------------------------------------------------------------
def _transfer_fields(username: Callable[[str], Resolver]) -> dict[str, dict[str, Any]]:
    return {
        "wh_transfer_orders": {
            "id": "id",
            "order_no": "order_no",
            "movement_type": "movement_type",
            "mode": "mode",
            "status": "status",
            "from_warehouse_id": "from_warehouse_id",
            "from_warehouse_name": _ref_attr("warehouses", "from_warehouse_id", "name"),
            "to_warehouse_id": "to_warehouse_id",
            "to_warehouse_name": _ref_attr("warehouses", "to_warehouse_id", "name"),
            "source_type": "source_type",
            "source_id": "source_id",
            "source_no": "source_no",
            "total_qty": "total_qty",
            "total_amount": "total_amount",
            "shipped_by_name": username("shipped_by"),
            "shipped_at": "shipped_at",
            "received_by_name": username("received_by"),
            "received_at": "received_at",
            "voided_at": "voided_at",
            "void_reason": "void_reason",
            "remark": "remark",
            "created_by_name": username("created_by"),
            "created_at": "created_at",
            "updated_at": "updated_at",
        },
        "wh_transfer_items": {
            "id": "id",
            "order_id": "order_id",
            "row_no": "row_no",
            "material_id": "material_id",
            "material_code": _material_attr("code"),
            "material_name": _material_attr("name"),
            "spec": _material_attr("spec"),
            "unit": _material_attr("unit"),
            "from_location_id": "from_location_id",
            "from_location_name": _ref_attr("locations", "from_location_id", "name"),
            "to_location_id": "to_location_id",
            "to_location_name": _ref_attr("locations", "to_location_id", "name"),
            "qty": "qty",
            "unit_cost": "unit_cost",
            "amount": "amount",
            "remark": "remark",
        },
    }


# ---------------------------------------------------------------------------
# 盘点单（含现场扫码记录）
# ---------------------------------------------------------------------------
def _stocktake_fields(username: Callable[[str], Resolver]) -> dict[str, dict[str, Any]]:
    return {
        "wh_stocktake_orders": {
            "id": "id",
            "order_no": "order_no",
            "warehouse_id": "warehouse_id",
            "warehouse_name": _ref_attr("warehouses", "warehouse_id", "name"),
            "status": "status",
            "scope_type": "scope_type",
            "total_items": "total_items",
            "diff_items": "diff_items",
            "counted_by_name": username("counted_by"),
            "counted_at": "counted_at",
            "recheck_by_name": username("recheck_by"),
            "recheck_at": "recheck_at",
            "posted_by_name": username("posted_by"),
            "posted_at": "posted_at",
            "voided_at": "voided_at",
            "void_reason": "void_reason",
            "remark": "remark",
            "created_by_name": username("created_by"),
            "created_at": "created_at",
            "updated_at": "updated_at",
        },
        "wh_stocktake_items": {
            "id": "id",
            "order_id": "order_id",
            "material_id": "material_id",
            "material_code": _material_attr("code"),
            "material_name": _material_attr("name"),
            "spec": _material_attr("spec"),
            "unit": _material_attr("unit"),
            "location_id": "location_id",
            "location_name": _ref_attr("locations", "location_id", "name"),
            "book_qty": "book_qty",
            "book_amount": "book_amount",
            "book_avg_cost": "book_avg_cost",
            "count_qty": "count_qty",
            "recheck_qty": "recheck_qty",
            "final_qty": "final_qty",
            "diff_qty": "diff_qty",
            "diff_amount": "diff_amount",
            "diff_reason": "diff_reason",
            "remark": "remark",
        },
        "wh_stocktake_assets": {
            "id": "id",
            "order_id": "order_id",
            "asset_id": "asset_id",
            "asset_code": _ref_attr("assets", "asset_id", "asset_code"),
            "scanned_code": "scanned_code",
            "scanned_location_id": "scanned_location_id",
            "scanned_location_name": _ref_attr("locations", "scanned_location_id", "name"),
            "scan_method": "scan_method",
            "scanned_by_name": username("scanned_by"),
            "scanned_at": "scanned_at",
            "resolved_action": "resolved_action",
            "resolved_at": "resolved_at",
            "note": "note",
        },
    }


# ---------------------------------------------------------------------------
# 组装 / 拆解单
# ---------------------------------------------------------------------------
def _assembly_fields(username: Callable[[str], Resolver]) -> dict[str, dict[str, Any]]:
    return {
        "assembly_orders": {
            "id": "id",
            "order_no": "order_no",
            "type": _assembly_type,
            "status": "status",
            "warehouse_id": "warehouse_id",
            "warehouse_name": _ref_attr("warehouses", "warehouse_id", "name"),
            "product_material_id": "product_material_id",
            "product_material_code": _ref_attr("materials", "product_material_id", "code"),
            "product_material_name": _ref_attr("materials", "product_material_id", "name"),
            "qty": "qty",
            "labor_cost": "labor_cost",
            "labor_note": "labor_note",
            "is_conversion": "is_conversion",
            "total_cost": "total_cost",
            "output_cost": "output_cost",
            "cost_diff_amount": "cost_diff_amount",
            "posted_by_name": username("posted_by"),
            "posted_at": "posted_at",
            "remark": "remark",
            "created_at": "created_at",
        },
        "assembly_lines": {
            "id": "id",
            "order_id": "order_id",
            "direction": "direction",
            "material_id": "material_id",
            "material_code": _material_attr("code"),
            "material_name": _material_attr("name"),
            "spec": _material_attr("spec"),
            "unit": _material_attr("unit"),
            "asset_id": "asset_id",
            "qty": "qty",
            "unit_cost": "unit_cost",
            "amount": "amount",
        },
    }


# ---------------------------------------------------------------------------
# 流水 / 移动链接 / 单据资产
# ---------------------------------------------------------------------------
def _move_fields(username: Callable[[str], Resolver]) -> dict[str, dict[str, Any]]:
    return {
        "stock_moves": {
            "id": "id",
            "warehouse_id": "warehouse_id",
            "warehouse_name": _ref_attr("warehouses", "warehouse_id", "name"),
            "location_id": "location_id",
            "location_name": _ref_attr("locations", "location_id", "name"),
            "material_id": "material_id",
            "material_code": _material_attr("code"),
            "material_name": _material_attr("name"),
            "spec": _material_attr("spec"),
            "unit": _material_attr("unit"),
            "biz_type": "biz_type",
            "qty_delta": "qty_delta",
            "amount_delta": "amount_delta",
            "unit_cost": "unit_cost",
            "balance_qty": "balance_qty",
            "balance_amount": "balance_amount",
            "doc_type": "doc_type",
            "doc_id": "doc_id",
            "doc_no": "doc_no",
            "doc_item_id": "doc_item_id",
            "source_type": "source_type",
            "source_id": "source_id",
            "source_no": "source_no",
            "operator_name": username("operator_id"),
            "occurred_at": "occurred_at",
            "remark": "remark",
            "entry_origin": "entry_origin",
            "purchase_contract_id": "purchase_contract_id",
            "supply_contract_id": "supply_contract_id",
        },
        "wh_movement_links": {
            "id": "id",
            "movement_id": "movement_id",
            "source_type": "source_type",
            "source_id": "source_id",
            "source_no": "source_no",
            "created_at": "created_at",
        },
        "wh_doc_assets": {
            "id": "id",
            "doc_type": "doc_type",
            "doc_id": "doc_id",
            "doc_item_id": "doc_item_id",
            "asset_id": "asset_id",
            "asset_code": _ref_attr("assets", "asset_id", "asset_code"),
            "role": "role",
            "created_at": "created_at",
        },
    }


# ---------------------------------------------------------------------------
# 资产（一物一码台账 / 成本变更 / 标签补打）
# ---------------------------------------------------------------------------
def _asset_fields(username: Callable[[str], Resolver]) -> dict[str, dict[str, Any]]:
    return {
        "inventory_assets": {
            "id": "id",
            "asset_code": "asset_code",
            "material_id": "material_id",
            "material_code_snapshot": "material_code_snapshot",
            "material_name": _material_attr("name"),
            "spec": _material_attr("spec"),
            "unit": _material_attr("unit"),
            "tracking_mode": _material_attr("tracking_mode"),
            "warehouse_id": "warehouse_id",
            "warehouse_name": _ref_attr("warehouses", "warehouse_id", "name"),
            "location_id": "location_id",
            "location_name": _ref_attr("locations", "location_id", "name"),
            "status": "status",
            "unit_cost": "unit_cost",
            "vendor_serial": "vendor_serial",
            "label_status": "label_status",
            "confirmed_at": "confirmed_at",
            "inbound_doc_type": "inbound_doc_type",
            "inbound_doc_id": "inbound_doc_id",
            "inbound_at": "inbound_at",
            "outbound_doc_type": "outbound_doc_type",
            "outbound_doc_id": "outbound_doc_id",
            "outbound_at": "outbound_at",
            "customer_id": "customer_id",
            "customer_name": _ref_attr("customers", "customer_id", "name"),
            "contract_id": "contract_id",
            "contract_no": _ref_attr("supply_contracts", "contract_id", "contract_no"),
            "inbound_purchase_contract_id": "inbound_purchase_contract_id",
            "inbound_purchase_contract_no": _ref_attr(
                "purchase_contracts", "inbound_purchase_contract_id", "contract_no"
            ),
            "allocated_supply_contract_id": "allocated_supply_contract_id",
            "allocated_supply_contract_no": _ref_attr(
                "supply_contracts", "allocated_supply_contract_id", "contract_no"
            ),
            "parent_asset_id": "parent_asset_id",
            "project_node_id": "project_node_id",
            "project_node_name": _ref_attr("project_nodes", "project_node_id", "name"),
            "delivery_confirmed_at": "delivery_confirmed_at",
            "delivery_confirmed_by_name": username("delivery_confirmed_by"),
            "delivery_note": "delivery_note",
            "remark": "remark",
            "created_at": "created_at",
            "updated_at": "updated_at",
        },
        "asset_cost_changes": {
            "id": "id",
            "asset_id": "asset_id",
            "old_cost": "old_cost",
            "new_cost": "new_cost",
            "diff": "diff",
            "source_type": "source_type",
            "source_id": "source_id",
            "source_no": "source_no",
            "changed_by_name": username("changed_by"),
            "changed_at": "changed_at",
            "note": "note",
        },
        "asset_label_reprints": {
            "id": "id",
            "asset_id": "asset_id",
            "reprinted_by_name": username("reprinted_by"),
            "reprinted_at": "reprinted_at",
            "note": "note",
        },
    }


def build_fields(username: Callable[[str], Resolver]) -> dict[str, dict[str, Any]]:
    """仓库/资产域全部表白名单（分域定义，合并为一个 FIELDS 片段）。"""
    out: dict[str, dict[str, Any]] = {}
    for builder in (
        _stock_fields, _inbound_fields, _outbound_fields, _transfer_fields,
        _stocktake_fields, _assembly_fields, _move_fields, _asset_fields,
    ):
        out.update(builder(username))
    return out
