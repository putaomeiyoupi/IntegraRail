# -*- coding: utf-8 -*-
"""一物一码读侧（B5-24 方案 C′）：serial 的库存事实一律从资产台账派生。

与 `inventory_actions`（写侧统一入库/出库动作）配对：
- 写：`stock_in` / `stock_out` 动资产台账 + 写事件流水，**不再维护 serial 的数量余额**；
- 读：库存列表 / 导出 / 概览 / 客户交付统计 / 供应商采购统计 对 serial 一律按
  `inventory_assets` 的状态·仓·客户聚合（数量物料仍读 `stock_balances` + `stock_moves`）。

「在仓」判据 = `inventory_actions.SERIAL_STOCK_STATUSES`
（在库 / 待检 / 已交付：客户仓里的已交付件算客户处现存；在途·耗用·报废·盘亏·拆解不算）。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from . import models
from .inventory_actions import SERIAL_STOCK_STATUSES

_ZERO = Decimal(0)


@dataclass
class DerivedBalance:
    """一物一码的派生库存行（只读视图，不落库；字段与 StockBalance 对齐供导出复用）。"""
    id: int
    warehouse_id: int
    location_id: Optional[int]
    material_id: int
    qty: Decimal
    amount: Decimal
    updated_at: Optional[datetime]


def _like_escape(s: str) -> str:
    return str(s).replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _d(x) -> Decimal:
    return Decimal(str(x or 0))


async def serial_stock_rows(
    db: AsyncSession, *,
    warehouse_id: Optional[int] = None,
    material_id: Optional[int] = None,
    location_id: Optional[int] = None,
    q: Optional[str] = None,
    include_external: bool = False,
) -> list[dict]:
    """一物一码在仓库存（按 仓×库位×物料 聚合）。返回带展示字段的 dict 列表。

    字段：warehouse_id / location_id / material_id / qty / amount / updated_at /
    wh_name / wh_code / loc_code / material / owner_type / owner_name / is_virtual / sort_order。
    """
    stmt = (
        select(
            models.InventoryAsset.warehouse_id, models.InventoryAsset.location_id,
            models.InventoryAsset.material_id,
            func.count(models.InventoryAsset.id),
            func.coalesce(func.sum(models.InventoryAsset.unit_cost), 0),
            func.max(models.InventoryAsset.updated_at),
        )
        .join(models.Warehouse, models.Warehouse.id == models.InventoryAsset.warehouse_id)
        .join(models.Material, models.Material.id == models.InventoryAsset.material_id)
        .where(models.InventoryAsset.status.in_(SERIAL_STOCK_STATUSES),
               models.Material.tracking_mode == "serial")
        .group_by(models.InventoryAsset.warehouse_id, models.InventoryAsset.location_id,
                  models.InventoryAsset.material_id)
    )
    if warehouse_id:
        stmt = stmt.where(models.InventoryAsset.warehouse_id == int(warehouse_id))
    elif not include_external:
        stmt = stmt.where(models.Warehouse.owner_type == models.OWNER_SELF)
    if material_id:
        stmt = stmt.where(models.InventoryAsset.material_id == int(material_id))
    if location_id:
        stmt = stmt.where(models.InventoryAsset.location_id == int(location_id))
    if q and q.strip():
        kw = f"%{_like_escape(q.strip())}%"
        stmt = stmt.where(or_(
            models.Material.code.ilike(kw, escape="\\"),
            models.Material.name.ilike(kw, escape="\\"),
            models.Material.spec.ilike(kw, escape="\\"),
        ))
    rows = (await db.execute(stmt)).all()
    if not rows:
        return []
    wh_ids = {int(r[0]) for r in rows if r[0] is not None}
    mat_ids = {int(r[2]) for r in rows if r[2] is not None}
    loc_ids = {int(r[1]) for r in rows if r[1] is not None}
    whs = {int(w.id): w for w in (await db.execute(
        select(models.Warehouse).where(models.Warehouse.id.in_(wh_ids)))).scalars().all()}
    mats = {int(m.id): m for m in (await db.execute(
        select(models.Material).where(models.Material.id.in_(mat_ids)))).scalars().all()}
    locs = {int(i): code for i, code in (await db.execute(
        select(models.WarehouseLocation.id, models.WarehouseLocation.code)
        .where(models.WarehouseLocation.id.in_(loc_ids)))).all()} if loc_ids else {}
    out: list[dict] = []
    for wid, lid, mid, cnt, amt, upd in rows:
        if wid is None or mid is None:
            continue
        w, m = whs.get(int(wid)), mats.get(int(mid))
        if w is None or m is None:
            continue
        out.append({
            "warehouse_id": int(wid), "location_id": int(lid) if lid is not None else None,
            "material_id": int(mid), "qty": _d(cnt), "amount": _d(amt), "updated_at": upd,
            "wh_name": w.name, "wh_code": w.code,
            "loc_code": locs.get(int(lid)) if lid is not None else None,
            "material": m, "owner_type": w.owner_type, "owner_name": w.owner_name,
            "is_virtual": bool(w.is_virtual), "sort_order": int(w.sort_order or 0),
        })
    return out


async def serial_asset_map(
    db: AsyncSession, *, statuses: tuple[str, ...] = SERIAL_STOCK_STATUSES,
    warehouse_ids: Optional[list[int]] = None, customer_id: Optional[int] = None,
    supplier_id: Optional[int] = None,
) -> dict[int, list[Decimal]]:
    """按物料聚合的 serial 资产 ``{material_id: [件数, 成本合计]}``（统计用）。

    - `warehouse_ids`：限定仓（客户仓现存 / 供仓现存）；
    - `customer_id`：限定资产当前归属客户（交付统计按 `inventory_assets.customer_id`）；
    - `supplier_id`：限定入库采购合同所属供应商（采购台账口径）。
    """
    stmt = (
        select(
            models.InventoryAsset.material_id,
            func.count(models.InventoryAsset.id),
            func.coalesce(func.sum(models.InventoryAsset.unit_cost), 0),
        )
        .join(models.Material, models.Material.id == models.InventoryAsset.material_id)
        .where(models.InventoryAsset.status.in_(statuses),
               models.Material.tracking_mode == "serial")
        .group_by(models.InventoryAsset.material_id)
    )
    if warehouse_ids is not None:
        if not warehouse_ids:
            return {}
        stmt = stmt.where(models.InventoryAsset.warehouse_id.in_(warehouse_ids))
    if customer_id is not None:
        stmt = stmt.where(models.InventoryAsset.customer_id == int(customer_id))
    if supplier_id is not None:
        stmt = stmt.join(
            models.PurchaseContract,
            models.PurchaseContract.id == models.InventoryAsset.inbound_purchase_contract_id,
        ).where(models.PurchaseContract.supplier_id == int(supplier_id))
    rows = (await db.execute(stmt)).all()
    return {int(mid): [_d(cnt), _d(amt)] for mid, cnt, amt in rows}


async def serial_warehouse_map(
    db: AsyncSession, warehouse_ids: list[int],
) -> list[tuple[int, int, Decimal, Decimal]]:
    """按 (仓, 物料) 聚合的 serial 在仓库存 ``[(warehouse_id, material_id, qty, amount)]``。"""
    if not warehouse_ids:
        return []
    rows = (await db.execute(
        select(
            models.InventoryAsset.warehouse_id, models.InventoryAsset.material_id,
            func.count(models.InventoryAsset.id),
            func.coalesce(func.sum(models.InventoryAsset.unit_cost), 0),
        )
        .join(models.Material, models.Material.id == models.InventoryAsset.material_id)
        .where(
            models.InventoryAsset.warehouse_id.in_(warehouse_ids),
            models.InventoryAsset.status.in_(SERIAL_STOCK_STATUSES),
            models.Material.tracking_mode == "serial",
        )
        .group_by(models.InventoryAsset.warehouse_id, models.InventoryAsset.material_id)
    )).all()
    return [(int(w), int(m), _d(q), _d(a)) for w, m, q, a in rows
            if w is not None and m is not None]


async def serial_overview(db: AsyncSession, owned_warehouse_ids: list[int]) -> tuple[int, Decimal, Decimal, int]:
    """自有仓 serial 概览 ``(sku_count, qty_sum, amount_sum, low_count)``。

    sku_count = 有在仓资产的（仓, 库位, 物料）行数；low_count = 现有量 1..10 的行数。
    """
    if not owned_warehouse_ids:
        return 0, _ZERO, _ZERO, 0
    stmt = (
        select(
            models.InventoryAsset.warehouse_id, models.InventoryAsset.location_id,
            models.InventoryAsset.material_id, func.count(models.InventoryAsset.id),
        )
        .join(models.Material, models.Material.id == models.InventoryAsset.material_id)
        .where(
            models.InventoryAsset.status.in_(SERIAL_STOCK_STATUSES),
            models.InventoryAsset.warehouse_id.in_(owned_warehouse_ids),
            models.Material.tracking_mode == "serial",
        )
        .group_by(models.InventoryAsset.warehouse_id, models.InventoryAsset.location_id,
                  models.InventoryAsset.material_id)
    )
    rows = (await db.execute(stmt)).all()
    qty_sum = _ZERO
    sku = 0
    low = 0
    for _wid, _lid, _mid, cnt in rows:
        c = _d(cnt)
        if c <= 0:
            continue
        sku += 1
        qty_sum += c
        if c <= 10:
            low += 1
    amt = await db.scalar(
        select(func.coalesce(func.sum(models.InventoryAsset.unit_cost), 0))
        .join(models.Material, models.Material.id == models.InventoryAsset.material_id)
        .where(
            models.InventoryAsset.status.in_(SERIAL_STOCK_STATUSES),
            models.InventoryAsset.warehouse_id.in_(owned_warehouse_ids),
            models.Material.tracking_mode == "serial",
        )
    )
    return sku, qty_sum, _d(amt), low


__all__ = [
    "DerivedBalance", "serial_asset_map", "serial_overview", "serial_stock_rows",
    "serial_warehouse_map",
]
