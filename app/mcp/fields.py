"""MCP 业务工具字段白名单（PLAN WP3 / 设计 §5.5）。

规则（**必须遵守，守公证在 WP4**）
--------------------------------
- 每个输出字段对应一个**源列**（字符串，必须是该表 ``__table__.columns`` 里的列名）
  或一个**解析函数** ``fn(obj, lookups) -> Any``（用于关联名等派生字段，如 ``customer_name``、
  ``material_code``、``created_by_name``）；
- **禁止** ``model.__dict__`` / 全量序列化；新增输出字段必须在这里显式登记；
- 契约守卫只校验字符串（源列）∈ 模型列；``_name`` / ``_display`` 等派生字段走解析函数，
  不能当模型列来断言（例如 ``material_name`` 是解析函数，不是 ``supply_items`` 的列）；
- 采购与供货的明细字段**不同名**（采购 ``ordered_qty`` / ``paid_amount``；供货
  ``delivered_qty`` / ``received_amount`` / ``transferred_qty``），按表各写一套；
- 用户外键（``created_by`` / ``adjusted_by``）一律解析成 ``*_name`` 输出，不返回用户其它字段；
- 金额/数量/日期按现有 ``schemas`` 的 JSON 序列化口径：``Decimal -> float``、
  ``date/datetime -> ISO 字符串``（本模块的 :func:`json_safe` 统一处理，不在工具层各写一套）。

批量解析（禁 N+1）
------------------
``load_users`` / ``load_customers`` / ``load_suppliers`` / ``load_materials`` /
``load_warehouses`` 各用**一次 IN 查询**装载整页关联对象，组成 ``lookups`` dict 传给
:func:`project`。各节按需多批装载时（如到货来源）再补对应 key。
"""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any, Callable, Iterable, Mapping, Optional

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models

Resolver = Callable[[Any, Mapping[str, Any]], Any]
FieldSpec = Any  # str（源列名）或 Resolver


def json_safe(value: Any) -> Any:
    """把 ORM 值转成 JSON 友好类型（对齐 FastAPI/Pydantic 响应序列化口径）。"""
    if isinstance(value, Decimal):
        return float(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, date):
        return value.isoformat()
    return value


def project(obj: Any, fields: Mapping[str, FieldSpec], lookups: Optional[Mapping[str, Any]] = None) -> dict:
    """按白名单把一行 ORM 对象投影成 dict（显式字段、禁止全量 dump）。"""
    lk = lookups or {}
    out: dict[str, Any] = {}
    for out_name, spec in fields.items():
        if isinstance(spec, str):
            value = getattr(obj, spec, None)
        else:
            value = spec(obj, lk)
        out[out_name] = json_safe(value)
    return out


# ---------------------------------------------------------------------------
# 解析函数工厂（全部为纯函数，便于复用与单测）
# ---------------------------------------------------------------------------
def _username(attr: str) -> Resolver:
    def _resolve(obj: Any, lk: Mapping[str, Any]) -> Optional[str]:
        uid = getattr(obj, attr, None)
        if uid is None:
            return None
        return lk.get("users", {}).get(uid)
    return _resolve


def _party_name(kind: str) -> Resolver:
    """``customer_id`` → lookups["customers"]；``supplier_id`` → lookups["suppliers"]。"""
    key = f"{kind}s"
    fk_attr = f"{kind}_id"

    def _resolve(obj: Any, lk: Mapping[str, Any]) -> Optional[str]:
        pid = getattr(obj, fk_attr, None)
        if pid is None:
            return None
        p = lk.get(key, {}).get(pid)
        return getattr(p, "name", None) if p is not None else None
    return _resolve


def _material_attr(attr: str) -> Resolver:
    def _resolve(obj: Any, lk: Mapping[str, Any]) -> Any:
        mid = getattr(obj, "material_id", None)
        if mid is None:
            return None
        m = lk.get("materials", {}).get(mid)
        return getattr(m, attr, None) if m is not None else None
    return _resolve


def _fk_material_attr(fk_attr: str, attr: str) -> Resolver:
    """任意 ``<x>_material_id`` 外键（如 BOM 的 ``component_material_id``）→ lookups["materials"] 属性。"""
    def _resolve(obj: Any, lk: Mapping[str, Any]) -> Any:
        mid = getattr(obj, fk_attr, None)
        if mid is None:
            return None
        m = lk.get("materials", {}).get(mid)
        return getattr(m, attr, None) if m is not None else None
    return _resolve


def _warehouse_name(fk_attr: str) -> Resolver:
    def _resolve(obj: Any, lk: Mapping[str, Any]) -> Optional[str]:
        wid = getattr(obj, fk_attr, None)
        if wid is None:
            return None
        w = lk.get("warehouses", {}).get(wid)
        return getattr(w, "name", None) if w is not None else None
    return _resolve


def _item_attr(fk_attr: str, attr: str) -> Resolver:
    """分摊明细 → 本合同明细的名称/规格（lookups["items"] 由调用方批量装载）。"""
    def _resolve(obj: Any, lk: Mapping[str, Any]) -> Any:
        iid = getattr(obj, fk_attr, None)
        if iid is None:
            return None
        it = lk.get("items", {}).get(iid)
        return getattr(it, attr, None) if it is not None else None
    return _resolve


# ---- 到货来源（供货）关联采购到货的派生字段（口径对齐 routers/sup_arrival.py）----
def _arrival_attr(attr: str) -> Resolver:
    def _resolve(obj: Any, lk: Mapping[str, Any]) -> Any:
        aid = getattr(obj, "purchase_arrival_id", None)
        if aid is None:
            return None
        a = lk.get("purchase_arrivals", {}).get(aid)
        return getattr(a, attr, None) if a is not None else None
    return _resolve


def _arrival_contract_no(obj: Any, lk: Mapping[str, Any]) -> Optional[str]:
    aid = getattr(obj, "purchase_arrival_id", None)
    a = lk.get("purchase_arrivals", {}).get(aid) if aid is not None else None
    if a is None:
        return None
    c = lk.get("purchase_contracts", {}).get(a.contract_id)
    return c.contract_no if c is not None else None


def _arrival_material_attr(col: str) -> Resolver:
    """"purchase_arrival → purchase_item → material" 的派生列（unit 取采购明细单位）。"""
    def _resolve(obj: Any, lk: Mapping[str, Any]) -> Any:
        aid = getattr(obj, "purchase_arrival_id", None)
        a = lk.get("purchase_arrivals", {}).get(aid) if aid is not None else None
        if a is None:
            return None
        item = lk.get("purchase_items", {}).get(a.item_id)
        if item is None:
            return None
        if col == "unit":
            return item.unit
        mat = lk.get("materials", {}).get(item.material_id)
        return getattr(mat, col, None) if mat is not None else None
    return _resolve


# ---------------------------------------------------------------------------
# 字段白名单（key = 数据表名；供契约守卫逐表核对源列）
# ---------------------------------------------------------------------------
FIELDS: dict[str, dict[str, FieldSpec]] = {
    "supply_contracts": {
        "id": "id",
        "contract_no": "contract_no",
        "external_no": "external_no",
        "customer_name": _party_name("customer"),
        "sign_date": "sign_date",
        "effective_date": "effective_date",
        "expiry_date": "expiry_date",
        "status": "status",
        "tax_rate": "tax_rate",
        "signed_amount": "signed_amount",
        "remark": "remark",
        "created_by_name": _username("created_by"),
        "created_at": "created_at",
        "updated_at": "updated_at",
    },
    "purchase_contracts": {
        "id": "id",
        "contract_no": "contract_no",
        "external_no": "external_no",
        "supplier_name": _party_name("supplier"),
        "sign_date": "sign_date",
        "status": "status",
        "tax_rate": "tax_rate",
        "signed_amount": "signed_amount",
        "remark": "remark",
        "created_by_name": _username("created_by"),
        "created_at": "created_at",
        "updated_at": "updated_at",
    },
    "supply_items": {
        "id": "id",
        "material_code": _material_attr("code"),
        "material_name": _material_attr("name"),
        "name": "name",
        "spec": "spec",
        "unit": "unit",
        "planned_qty": "planned_qty",
        "unit_price": "unit_price",
        "tax_rate": "tax_rate",
        "delivered_qty": "delivered_qty",
        "arrived_qty": "arrived_qty",
        "transferred_qty": "transferred_qty",
        "priced_qty": "priced_qty",
        "line_amount": "line_amount",
        "rounding_adj": "rounding_adj",
        "received_amount": "received_amount",
        "remark": "remark",
        "created_by_name": _username("created_by"),
        "created_at": "created_at",
        "updated_at": "updated_at",
    },
    "purchase_items": {
        "id": "id",
        "material_code": _material_attr("code"),
        "material_name": _material_attr("name"),
        "name": "name",
        "spec": "spec",
        "unit": "unit",
        "planned_qty": "planned_qty",
        "unit_price": "unit_price",
        "tax_rate": "tax_rate",
        "ordered_qty": "ordered_qty",
        "arrived_qty": "arrived_qty",
        "priced_qty": "priced_qty",
        "paid_amount": "paid_amount",
        "line_amount": "line_amount",
        "rounding_adj": "rounding_adj",
        "remark": "remark",
        "created_by_name": _username("created_by"),
        "created_at": "created_at",
        "updated_at": "updated_at",
    },
    "supply_qty_adjustments": {
        "id": "id",
        "item_id": "item_id",
        "old_qty": "old_qty",
        "new_qty": "new_qty",
        "old_tax_rate": "old_tax_rate",
        "new_tax_rate": "new_tax_rate",
        "reason": "reason",
        "adjusted_by_name": _username("adjusted_by"),
        "adjusted_at": "adjusted_at",
        "created_at": "created_at",
    },
    "purchase_qty_adjustments": {
        "id": "id",
        "item_id": "item_id",
        "old_qty": "old_qty",
        "new_qty": "new_qty",
        "old_tax_rate": "old_tax_rate",
        "new_tax_rate": "new_tax_rate",
        "reason": "reason",
        "adjusted_by_name": _username("adjusted_by"),
        "adjusted_at": "adjusted_at",
        "created_at": "created_at",
    },
    "pricing_applies": {
        "id": "id",
        "period": "period",
        "apply_date": "apply_date",
        "count": "count",
        "amount_no_tax": "amount_no_tax",
        "amount_with_tax": "amount_with_tax",
        "items": "items",
        "is_lump_sum": "is_lump_sum",
        "created_by_name": _username("created_by"),
        "created_at": "created_at",
        "updated_at": "updated_at",
        "voided_at": "voided_at",
        "void_reason": "void_reason",
    },
    "purchase_pricing_applies": {
        "id": "id",
        "period": "period",
        "apply_date": "apply_date",
        "count": "count",
        "amount_no_tax": "amount_no_tax",
        "amount_with_tax": "amount_with_tax",
        "items": "items",
        "is_lump_sum": "is_lump_sum",
        "created_by_name": _username("created_by"),
        "created_at": "created_at",
        "updated_at": "updated_at",
        "voided_at": "voided_at",
        "void_reason": "void_reason",
    },
    "supply_pricing_deductions": {
        "id": "id",
        "pricing_apply_id": "pricing_apply_id",
        "lump_pricing_apply_id": "lump_pricing_apply_id",
        "amount": "amount",
        "created_at": "created_at",
        "updated_at": "updated_at",
    },
    "purchase_pricing_deductions": {
        "id": "id",
        "pricing_apply_id": "pricing_apply_id",
        "lump_pricing_apply_id": "lump_pricing_apply_id",
        "amount": "amount",
        "created_at": "created_at",
        "updated_at": "updated_at",
    },
    "rounding_adjustments": {
        "id": "id",
        "line_table": "line_table",
        "line_id": "line_id",
        "total_amount": "total_amount",
        "lines_sum": "lines_sum",
        "diff": "diff",
        "adjusted_amount": "adjusted_amount",
        "created_by_name": _username("created_by"),
        "created_at": "created_at",
    },
    "supply_collections": {
        "id": "id",
        "collection_no": "collection_no",
        "pricing_apply_id": "pricing_apply_id",
        "supply_item_id": "supply_item_id",
        "amount": "amount",
        "collect_date": "collect_date",
        "payer": "payer",
        "method": "method",
        "remark": "remark",
        "created_by_name": _username("created_by"),
        "created_at": "created_at",
        "updated_at": "updated_at",
        "voided_at": "voided_at",
        "void_reason": "void_reason",
    },
    "purchase_payments": {
        "id": "id",
        "payment_no": "payment_no",
        "pricing_apply_id": "pricing_apply_id",
        "purchase_item_id": "purchase_item_id",
        "amount": "amount",
        "pay_date": "pay_date",
        "payee": "payee",
        "method": "method",
        "remark": "remark",
        "created_by_name": _username("created_by"),
        "created_at": "created_at",
        "updated_at": "updated_at",
        "voided_at": "voided_at",
        "void_reason": "void_reason",
    },
    "supply_collection_shares": {
        "id": "id",
        "supply_item_id": "supply_item_id",
        "item_name": _item_attr("supply_item_id", "name"),
        "item_spec": _item_attr("supply_item_id", "spec"),
        "share_amount": "share_amount",
        "weight": "weight",
        "created_at": "created_at",
    },
    "purchase_payment_shares": {
        "id": "id",
        "purchase_item_id": "purchase_item_id",
        "item_name": _item_attr("purchase_item_id", "name"),
        "item_spec": _item_attr("purchase_item_id", "spec"),
        "share_amount": "share_amount",
        "weight": "weight",
        "created_at": "created_at",
    },
    "payment_matches": {
        "id": "id",
        "collection_id": "collection_id",
        "payment_id": "payment_id",
        "matched_amount": "matched_amount",
        "note": "note",
        "created_by_name": _username("created_by"),
        "created_at": "created_at",
    },
    "amount_events": {
        "id": "id",
        "side": "side",
        "item_id": "item_id",
        "delta": "delta",
        "txid": "txid",
        "at": "at",
        "op": "op",
    },
    "supply_shipments": {
        "id": "id",
        "item_id": "item_id",
        "kind": "kind",
        "parent_shipment_id": "parent_shipment_id",
        "shipment_no": "shipment_no",
        "qty": "qty",
        "shipment_date": "shipment_date",
        "expected_date": "expected_date",
        "receiver": "receiver",
        "order_no": "order_no",
        "fulfillment": "fulfillment",
        "fulfillment_plan": "fulfillment_plan",
        "from_warehouse_name": _warehouse_name("from_warehouse_id"),
        "to_warehouse_name": _warehouse_name("to_warehouse_id"),
        "purchase_contract_no": "purchase_contract_no",
        "remark": "remark",
        "serial_numbers": "serial_numbers",
        "created_by_name": _username("created_by"),
        "created_at": "created_at",
        "updated_at": "updated_at",
        "voided_at": "voided_at",
        "void_reason": "void_reason",
    },
    "purchase_orders": {
        "id": "id",
        "item_id": "item_id",
        "order_no": "order_no",
        "qty": "qty",
        "order_date": "order_date",
        "expected_date": "expected_date",
        "deliver_to_warehouse_name": _warehouse_name("deliver_to_warehouse_id"),
        "from_warehouse_name": _warehouse_name("from_warehouse_id"),
        "supply_contract_no": "supply_contract_no",
        "supply_shipment_id": "supply_shipment_id",
        "remark": "remark",
        "created_by_name": _username("created_by"),
        "created_at": "created_at",
        "updated_at": "updated_at",
        "voided_at": "voided_at",
        "void_reason": "void_reason",
    },
    "supply_arrival_sources": {
        "id": "id",
        "supply_shipment_id": "supply_shipment_id",
        "purchase_arrival_id": "purchase_arrival_id",
        "purchase_contract_no": _arrival_contract_no,
        "arrival_no": _arrival_attr("arrival_no"),
        "material_code": _arrival_material_attr("code"),
        "name": _arrival_material_attr("name"),
        "spec": _arrival_material_attr("spec"),
        "unit": _arrival_material_attr("unit"),
        "qty_pieces": "qty_pieces",
        "qty_per_snapshot": "qty_per_snapshot",
        "created_at": "created_at",
    },
    "purchase_arrivals": {
        "id": "id",
        "item_id": "item_id",
        "arrival_no": "arrival_no",
        "qty": "qty",
        "arrival_date": "arrival_date",
        "warehouse_name": _warehouse_name("warehouse_id"),
        "from_warehouse_name": _warehouse_name("from_warehouse_id"),
        "supply_contract_no": "supply_contract_no",
        "order_no": "order_no",
        "purchase_order_id": "purchase_order_id",
        "serial_numbers": "serial_numbers",
        "remark": "remark",
        "created_by_name": _username("created_by"),
        "created_at": "created_at",
        "updated_at": "updated_at",
        "voided_at": "voided_at",
        "void_reason": "void_reason",
    },
    "purchase_signoffs": {
        "id": "id",
        "signoff_no": "signoff_no",
        "arrival_id": "arrival_id",
        "warehouse_name": _warehouse_name("warehouse_id"),
        "qty": "qty",
        "signoff_date": "signoff_date",
        "handler": "handler",
        "remark": "remark",
        "serial_numbers": "serial_numbers",
        "created_by_name": _username("created_by"),
        "created_at": "created_at",
        "updated_at": "updated_at",
    },
    "transfer_records": {
        "id": "id",
        "transfer_no": "transfer_no",
        "shipment_id": "shipment_id",
        "from_warehouse_name": _warehouse_name("from_warehouse_id"),
        "to_warehouse_name": _warehouse_name("to_warehouse_id"),
        "qty": "qty",
        "transfer_date": "transfer_date",
        "handler": "handler",
        "remark": "remark",
        "serial_numbers": "serial_numbers",
        "created_by_name": _username("created_by"),
        "created_at": "created_at",
        "updated_at": "updated_at",
        "voided_at": "voided_at",
        "void_reason": "void_reason",
    },
    "supply_sku_conversions": {
        "id": "id",
        "assembly_order_id": "assembly_order_id",
        "from_item_id": "from_item_id",
        "to_item_id": "to_item_id",
        "from_qty": "from_qty",
        "to_qty": "to_qty",
        "from_arrival_ids": "from_arrival_ids",
        "to_arrival_id": "to_arrival_id",
        "status": "status",
        "created_by_name": _username("created_by"),
        "created_at": "created_at",
        "voided_at": "voided_at",
    },
    "categories": {
        "id": "id",
        "parent_id": "parent_id",
        "level": "level",
        "name": "name",
        "created_at": "created_at",
        "updated_at": "updated_at",
    },
    # ---- 往来单位（WP5）：customers / suppliers 两表同构；party_addresses 地址簿 ----
    "customers": {
        "id": "id",
        "code": "code",
        "name": "name",
        "contact": "contact",
        "phone": "phone",
        "address": "address",
        "is_active": "is_active",
        "created_at": "created_at",
        "updated_at": "updated_at",
    },
    "suppliers": {
        "id": "id",
        "code": "code",
        "name": "name",
        "contact": "contact",
        "phone": "phone",
        "address": "address",
        "is_active": "is_active",
        "created_at": "created_at",
        "updated_at": "updated_at",
    },
    "party_addresses": {
        "id": "id",
        "label": "label",
        "address": "address",
        "contact": "contact",
        "phone": "phone",
        "is_default": "is_default",
        "is_active": "is_active",
        "created_at": "created_at",
        "updated_at": "updated_at",
    },
    # ---- 物资主数据（WP5）：materials / material_boms / material_bom_changes ----
    "materials": {
        "id": "id",
        "code": "code",
        "name": "name",
        "spec": "spec",
        "brand": "brand",
        "unit": "unit",
        "category": "category",
        "photo_url": "photo_url",
        "doc_url": "doc_url",
        "is_active": "is_active",
        "version_tag": "version_tag",
        "supersedes_material_id": "supersedes_material_id",
        "is_whole_unit": "is_whole_unit",
        "ref_price": "ref_price",
        "ref_price_base": "ref_price_base",
        "ref_price_at": "ref_price_at",
        "tracking_mode": "tracking_mode",
        "created_at": "created_at",
        "updated_at": "updated_at",
    },
    "material_boms": {
        "id": "id",
        "product_material_id": "product_material_id",
        "component_material_id": "component_material_id",
        "component_code": _fk_material_attr("component_material_id", "code"),
        "component_name": _fk_material_attr("component_material_id", "name"),
        "component_spec": _fk_material_attr("component_material_id", "spec"),
        "component_unit": _fk_material_attr("component_material_id", "unit"),
        "qty_per": "qty_per",
        "is_active": "is_active",
        "remark": "remark",
        "created_at": "created_at",
        "updated_at": "updated_at",
    },
    "material_bom_changes": {
        "id": "id",
        "material_id": "material_id",
        "bom_row_id": "bom_row_id",
        "action": "action",
        "old_qty": "old_qty",
        "new_qty": "new_qty",
        "reason": "reason",
        "actor_name": _username("actor_id"),
        "created_at": "created_at",
    },
}

# 仓库/资产域白名单在独立模块（WP6 起，fields.py 控 800 行门禁）；合并进同一 FIELDS。
from .fields_warehouse import build_fields as _build_warehouse_fields
# 调试域白名单（WP7 起，同上独立模块）；合并进同一 FIELDS。
from .fields_commissioning import build_fields as _build_commissioning_fields

FIELDS.update(_build_warehouse_fields(_username))
FIELDS.update(_build_commissioning_fields(_username))

#: 需要做源列存在性断言的入口（合约：字符串项 ∈ 对应表列；解析函数项不参与）
SOURCE_TABLES = tuple(FIELDS.keys())


# ---------------------------------------------------------------------------
# 批量装载（一次 IN 查询；禁逐行 relationship 触发 N+1）
# ---------------------------------------------------------------------------
def _clean_ids(ids: Iterable[Any]) -> set[int]:
    return {int(i) for i in ids if i is not None}


async def load_users(db: AsyncSession, ids: Iterable[Any]) -> dict[int, str]:
    clean = _clean_ids(ids)
    if not clean:
        return {}
    rows = (await db.execute(
        select(models.User.id, models.User.username).where(models.User.id.in_(clean))
    )).all()
    return {int(r[0]): r[1] for r in rows}


async def load_customers(db: AsyncSession, ids: Iterable[Any]) -> dict[int, Any]:
    clean = _clean_ids(ids)
    if not clean:
        return {}
    rows = (await db.execute(select(models.Customer).where(models.Customer.id.in_(clean)))).scalars().all()
    return {r.id: r for r in rows}


async def load_suppliers(db: AsyncSession, ids: Iterable[Any]) -> dict[int, Any]:
    clean = _clean_ids(ids)
    if not clean:
        return {}
    rows = (await db.execute(select(models.Supplier).where(models.Supplier.id.in_(clean)))).scalars().all()
    return {r.id: r for r in rows}


async def load_materials(db: AsyncSession, ids: Iterable[Any]) -> dict[int, Any]:
    clean = _clean_ids(ids)
    if not clean:
        return {}
    rows = (await db.execute(select(models.Material).where(models.Material.id.in_(clean)))).scalars().all()
    return {r.id: r for r in rows}


async def load_warehouses(db: AsyncSession, ids: Iterable[Any]) -> dict[int, Any]:
    clean = _clean_ids(ids)
    if not clean:
        return {}
    rows = (await db.execute(select(models.Warehouse).where(models.Warehouse.id.in_(clean)))).scalars().all()
    return {r.id: r for r in rows}


async def load_locations(db: AsyncSession, ids: Iterable[Any]) -> dict[int, Any]:
    clean = _clean_ids(ids)
    if not clean:
        return {}
    rows = (
        await db.execute(
            select(models.WarehouseLocation).where(models.WarehouseLocation.id.in_(clean))
        )
    ).scalars().all()
    return {r.id: r for r in rows}


async def load_project_nodes(db: AsyncSession, ids: Iterable[Any]) -> dict[int, Any]:
    clean = _clean_ids(ids)
    if not clean:
        return {}
    rows = (
        await db.execute(select(models.ProjectNode).where(models.ProjectNode.id.in_(clean)))
    ).scalars().all()
    return {r.id: r for r in rows}


async def load_supply_contracts(db: AsyncSession, ids: Iterable[Any]) -> dict[int, Any]:
    clean = _clean_ids(ids)
    if not clean:
        return {}
    rows = (
        await db.execute(
            select(models.SupplyContract).where(models.SupplyContract.id.in_(clean))
        )
    ).scalars().all()
    return {r.id: r for r in rows}


async def load_purchase_contracts(db: AsyncSession, ids: Iterable[Any]) -> dict[int, Any]:
    clean = _clean_ids(ids)
    if not clean:
        return {}
    rows = (
        await db.execute(
            select(models.PurchaseContract).where(models.PurchaseContract.id.in_(clean))
        )
    ).scalars().all()
    return {r.id: r for r in rows}


async def load_assets(db: AsyncSession, ids: Iterable[Any]) -> dict[int, Any]:
    clean = _clean_ids(ids)
    if not clean:
        return {}
    rows = (
        await db.execute(select(models.InventoryAsset).where(models.InventoryAsset.id.in_(clean)))
    ).scalars().all()
    return {r.id: r for r in rows}
