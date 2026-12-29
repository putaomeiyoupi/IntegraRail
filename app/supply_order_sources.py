# -*- coding: utf-8 -*-
"""供货下单的「多来源分配」：库存销售多仓 + 采购合同多分配（走查 M-12，2026-12-28）。

本模块只管**下单计划层**的校验/读写（不 commit）：
- 库存销售：可选多个我方仓、每个仓填出库数量；每仓 ≤ 该仓现有可用量，合计 = 下单数量；
  分仓明细落 `supply_shipment_stock_sources`（`from_warehouse_id` 记首个源仓兼容旧读法）。
- 采购同物料：`purchase_allocations` 逐条给数量，合计 = 下单数量（校验在 sup_shipment 内，
  因还涉及行锁/跨合同 ACL/占用检查）。

「现有可用量」口径：数量物料 = `stock_balances.qty − 有效预留`（与从库存到货同口径，
不含 M-15 待检量）；一物一码 = 该仓在库、未归属供货合同的实物码件数（与选码候选同口径）。
"""
from __future__ import annotations

from decimal import Decimal
from typing import Iterable

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from . import models, schemas, stock_reservation
from .constants import ASSET_IN_STOCK
from .helpers import require_warehouse

_Q4 = Decimal("0.0001")


def _q4(v) -> Decimal:
    return Decimal(str(v or 0)).quantize(_Q4)


def _fmt_qty(v: Decimal) -> str:
    s = format(v.normalize(), "f")
    return s.rstrip("0").rstrip(".") if "." in s else s


def _is_serial(mat: models.Material) -> bool:
    return (mat.tracking_mode or "quantity") == "serial"


async def material_available_in_warehouse(
    db: AsyncSession, mat: models.Material, warehouse_id: int,
) -> Decimal:
    """该物资在该仓的现有可用量（口径见模块 docstring）。"""
    if _is_serial(mat):
        cnt = await db.scalar(
            select(func.count()).select_from(models.InventoryAsset).where(
                models.InventoryAsset.material_id == int(mat.id),
                models.InventoryAsset.warehouse_id == int(warehouse_id),
                models.InventoryAsset.status == ASSET_IN_STOCK,
                models.InventoryAsset.contract_id.is_(None),
            )
        )
        return Decimal(int(cnt or 0)).quantize(_Q4)
    bal = await stock_reservation.balance_qty(db, int(mat.id), int(warehouse_id))
    reserved = await stock_reservation.reserved_qty(db, int(mat.id), int(warehouse_id))
    avail = Decimal(str(bal)) - Decimal(str(reserved))
    return _q4(avail if avail > 0 else 0)


async def stock_source_warehouses(db: AsyncSession, item: models.SupplyItem) -> list[dict]:
    """下单页「我方源仓」候选：启用自有非虚拟仓中、该物资现有可用量 > 0 的仓。"""
    mat = await db.get(models.Material, int(item.material_id))
    if mat is None:
        raise HTTPException(status_code=400, detail="供货明细关联的物资不存在")
    whs = (await db.execute(
        select(models.Warehouse).where(
            models.Warehouse.is_active.is_(True),
            models.Warehouse.owner_type == models.OWNER_SELF,
            models.Warehouse.is_virtual.is_(False),
        ).order_by(models.Warehouse.sort_order, models.Warehouse.id)
    )).scalars().all()
    out: list[dict] = []
    for w in whs:
        avail = await material_available_in_warehouse(db, mat, int(w.id))
        if avail <= 0:
            continue
        out.append({
            "warehouse_id": int(w.id), "warehouse_code": w.code, "warehouse_name": w.name,
            "qty": float(avail), "unit": mat.unit,
            "tracking_mode": (mat.tracking_mode or "quantity"),
        })
    return out


async def plan_stock_sources(
    db: AsyncSession, *, item: models.SupplyItem, payload,
) -> list[dict]:
    """校验库存销售分仓来源；返回 ``[{"warehouse_id", "qty"(Decimal)}]``。

    校验顺序：非空 → 重复仓 → 每仓数量>0 → 合计=下单数量 → 逐仓自有/现有量足够。
    """
    sources = list(payload.stock_sources or [])
    if not sources:
        raise HTTPException(status_code=400, detail="库存销售必须至少选择一个我方源仓并填写出库数量")
    parsed: list[tuple[int, Decimal]] = []
    seen: set[int] = set()
    for s in sources:
        wid = int(s.warehouse_id)
        qty = _q4(s.qty)
        if wid in seen:
            raise HTTPException(status_code=400, detail="同一仓库不能重复选择，请合并为一行")
        if qty <= 0:
            raise HTTPException(status_code=400, detail="各仓库出库数量必须大于 0")
        seen.add(wid)
        parsed.append((wid, qty))
    target = _q4(payload.qty)
    total = sum((q for _, q in parsed), Decimal(0)).quantize(_Q4)
    if total != target:
        raise HTTPException(
            status_code=400,
            detail=(
                f"库存销售各仓库出库数量合计为 {_fmt_qty(total)}，"
                f"与本次下单数量 {_fmt_qty(target)} 不一致，请调整各仓库出库数量"
            ),
        )
    mat = await db.get(models.Material, int(item.material_id))
    if mat is None:
        raise HTTPException(status_code=400, detail="供货明细关联的物资不存在")
    out: list[dict] = []
    for wid, qty in parsed:
        wh = await require_warehouse(db, wid, field="源仓")
        if wh.owner_type != models.OWNER_SELF:
            raise HTTPException(status_code=400, detail="库存销售的源仓必须是我方仓")
        if wh.is_virtual:
            raise HTTPException(status_code=400, detail=f"「{wh.name}」是虚拟仓，不能作为库存销售源仓")
        avail = await material_available_in_warehouse(db, mat, wid)
        if qty > avail:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"仓库「{wh.name}」该物资现有可用数量为 {_fmt_qty(avail)}，"
                    f"本次出库数量 {_fmt_qty(qty)} 超出该仓现有数量"
                ),
            )
        out.append({"warehouse_id": int(wh.id), "qty": qty})
    return out


async def add_stock_source_rows(
    db: AsyncSession, *, shipment_id: int, plan: Iterable[dict],
) -> None:
    """把分仓计划落库（shipment 已 flush 出 id；不 commit）。"""
    for row in plan:
        db.add(models.SupplyShipmentStockSource(
            shipment_id=int(shipment_id), warehouse_id=int(row["warehouse_id"]),
            qty=_q4(row["qty"]),
        ))
    await db.flush()


async def fill_stock_sources(db: AsyncSession, reads: list) -> None:
    """批量回填读模型 `stock_sources`（仓名/编码/数量；按仓 id 升序）。"""
    if not reads:
        return
    ids = [int(r.id) for r in reads if getattr(r, "id", None)]
    if not ids:
        return
    rows = (await db.execute(
        select(models.SupplyShipmentStockSource)
        .where(models.SupplyShipmentStockSource.shipment_id.in_(ids))
        .order_by(models.SupplyShipmentStockSource.id)
    )).scalars().all()
    if not rows:
        return
    wh_ids = {int(r.warehouse_id) for r in rows}
    whs = {
        int(w.id): w for w in (await db.execute(
            select(models.Warehouse).where(models.Warehouse.id.in_(wh_ids))
        )).scalars().all()
    }
    by_ship: dict[int, list] = {}
    for r in rows:
        w = whs.get(int(r.warehouse_id))
        by_ship.setdefault(int(r.shipment_id), []).append(schemas.ShipmentStockSourceRead(
            warehouse_id=int(r.warehouse_id),
            warehouse_code=w.code if w else None,
            warehouse_name=w.name if w else None,
            qty=float(_q4(r.qty)),
        ))
    for r in reads:
        got = by_ship.get(int(r.id))
        if got:
            r.stock_sources = got


async def allowed_stock_source_ids(db: AsyncSession, ship: models.SupplyShipment) -> set[int]:
    """库存销售单据允许的源仓集合（下单行 = 分仓明细；到货行 = 自身 from_warehouse_id）。"""
    ids: set[int] = set()
    if ship.from_warehouse_id:
        ids.add(int(ship.from_warehouse_id))
    rows = (await db.execute(
        select(models.SupplyShipmentStockSource.warehouse_id).where(
            models.SupplyShipmentStockSource.shipment_id == int(ship.id)
        )
    )).scalars().all()
    ids.update(int(x) for x in rows)
    return ids
