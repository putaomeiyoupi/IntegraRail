# -*- coding: utf-8 -*-
"""v7 P3：数量记账物料的供货库存预留。

一物一码用码绑定当预留；数量物料必须在供货到货时占用可用量，否则两份合同
可以把同一批库存各承诺一次。

约定（服务层唯一入口，路由不要直接改 stock_reservations）：
- 到货 → active；到货作废 → released；
- 移交 → 按数量 consumed（部分消耗拆行，总量守恒）；
- 移交作废且冲销库存 → 恢复 active；
- 可用量 = 仓库/物料余额 − Σ active。
"""
from __future__ import annotations

from decimal import Decimal
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from . import models
from .constants import RESERVATION_ACTIVE, RESERVATION_CONSUMED, RESERVATION_RELEASED


def _q(v) -> Decimal:
    return Decimal(str(v or 0)).quantize(Decimal("0.0001"))


async def balance_qty(
    db: AsyncSession, material_id: int, warehouse_id: int,
) -> Decimal:
    q = await db.scalar(
        select(func.coalesce(func.sum(models.StockBalance.qty), 0)).where(
            models.StockBalance.material_id == int(material_id),
            models.StockBalance.warehouse_id == int(warehouse_id),
        )
    )
    return _q(q)


async def reserved_qty(
    db: AsyncSession, material_id: int, warehouse_id: int,
) -> Decimal:
    q = await db.scalar(
        select(func.coalesce(func.sum(models.StockReservation.qty), 0)).where(
            models.StockReservation.material_id == int(material_id),
            models.StockReservation.warehouse_id == int(warehouse_id),
            models.StockReservation.status == RESERVATION_ACTIVE,
        )
    )
    return _q(q)


async def available_qty(
    db: AsyncSession, material_id: int, warehouse_id: int, *, lock: bool = False,
) -> Decimal:
    """可用量 = 余额 − 有效预留。

    ``lock=True``（B6-01）：先对 `(warehouse_id, material_id, location_id IS NULL)` 余额行
    `SELECT … FOR UPDATE` 串行化同仓同物料的并发到货（此前锁的是供货下单行，跨合同并发会超预留）。
    """
    if lock:
        await db.execute(
            select(models.StockBalance.id).where(
                models.StockBalance.warehouse_id == int(warehouse_id),
                models.StockBalance.material_id == int(material_id),
                models.StockBalance.location_id.is_(None),
            ).with_for_update()
        )
    return _q(await balance_qty(db, material_id, warehouse_id) - await reserved_qty(db, material_id, warehouse_id))


async def reserve(
    db: AsyncSession, *, material_id: int, warehouse_id: int, supply_item_id: int,
    supply_shipment_id: int, qty, user_id: Optional[int],
) -> models.StockReservation:
    q = _q(qty)
    if q <= 0:
        raise HTTPException(400, "预留数量必须大于 0")
    row = models.StockReservation(
        material_id=int(material_id), warehouse_id=int(warehouse_id),
        supply_item_id=int(supply_item_id), supply_shipment_id=int(supply_shipment_id),
        qty=q, status=RESERVATION_ACTIVE, created_by=user_id,
    )
    db.add(row)
    await db.flush()
    return row


async def release_shipment(db: AsyncSession, supply_shipment_id: int) -> int:
    """到货作废：该到货的 active 预留全部释放。"""
    rows = (await db.execute(
        select(models.StockReservation).where(
            models.StockReservation.supply_shipment_id == int(supply_shipment_id),
            models.StockReservation.status == RESERVATION_ACTIVE,
        ).with_for_update()
    )).scalars().all()
    for r in rows:
        r.status = RESERVATION_RELEASED
    return len(rows)


async def consume_for_transfer(
    db: AsyncSession, transfer, *, supply_item_id: int, material_id: int,
    warehouse_id: int, qty,
) -> int:
    """移交消耗该供货明细的 active 预留；无预留则按 legacy 放行（返回 0）。"""
    want = _q(qty)
    rows = (await db.execute(
        select(models.StockReservation).where(
            models.StockReservation.supply_item_id == int(supply_item_id),
            models.StockReservation.material_id == int(material_id),
            models.StockReservation.warehouse_id == int(warehouse_id),
            models.StockReservation.status == RESERVATION_ACTIVE,
        ).order_by(models.StockReservation.id).with_for_update()
    )).scalars().all()
    if not rows:
        return 0  # 历史/legacy 到货没有预留，保持可移交
    total = sum((_q(r.qty) for r in rows), Decimal("0"))
    if total + Decimal("0.0001") < want:
        raise HTTPException(
            400,
            f"该供货明细的库存预留不足：需 {want}，当前有效预留 {total}；"
            "请先确认到货或检查是否有其它消耗",
        )
    left = want
    for r in rows:
        if left <= 0:
            break
        take = min(_q(r.qty), left)
        if take == _q(r.qty):
            r.status = RESERVATION_CONSUMED
            r.consumed_transfer_id = int(transfer.id)
        else:
            r.qty = _q(r.qty) - take
            db.add(models.StockReservation(
                material_id=r.material_id, warehouse_id=r.warehouse_id,
                supply_item_id=r.supply_item_id, supply_shipment_id=r.supply_shipment_id,
                qty=take, status=RESERVATION_CONSUMED,
                consumed_transfer_id=int(transfer.id), created_by=r.created_by,
            ))
        left -= take
    return int(want)


async def restore_for_transfer(db: AsyncSession, transfer_id: int) -> int:
    """移交作废且冲销库存：把该次消耗的预留恢复为 active。"""
    rows = (await db.execute(
        select(models.StockReservation).where(
            models.StockReservation.consumed_transfer_id == int(transfer_id),
            models.StockReservation.status == RESERVATION_CONSUMED,
        ).with_for_update()
    )).scalars().all()
    for r in rows:
        r.status = RESERVATION_ACTIVE
        r.consumed_transfer_id = None
    return len(rows)
