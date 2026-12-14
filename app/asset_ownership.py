# -*- coding: utf-8 -*-
"""实物码「归属」= 供货到货（v7 P2b，2026-12-14）。

v7 定调：**绑定供货合同只能由供货到货产生**。所以这里不再是“改 contract_id 字段”，
而是“把在库、未分配的实物码确认到货到目标合同”：
  - 已归属的码：拒绝；要换客户必须先作废对应到货；
  - 未分配、在库的码：找目标合同下同物料、待定/库存销售的供货下单 → 生成供货到货；
  - 不调整清单数量、不改合同金额，只做绑定 + 到货。
"""
from __future__ import annotations

from datetime import date
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from . import models, schemas, supply_stock_arrival
from .constants import (
    ASSET_IN_STOCK, CONTRACT_ACTIVE, CONTRACT_DRAFT, FULFILLMENT_PENDING, FULFILLMENT_STOCK,
)


async def _open_order(db: AsyncSession, contract_id: int, material_id: int):
    """目标合同下、同物料、仍有未到货量的供货下单（待定/库存销售）。"""
    rows = (await db.execute(
        select(models.SupplyShipment)
        .join(models.SupplyItem, models.SupplyItem.id == models.SupplyShipment.item_id)
        .where(
            models.SupplyShipment.contract_id == int(contract_id),
            models.SupplyShipment.kind == "order",
            models.SupplyShipment.voided_at.is_(None),
            models.SupplyItem.material_id == int(material_id),
            models.SupplyItem.deleted_at.is_(None),
            models.SupplyShipment.fulfillment_plan.in_(
                (FULFILLMENT_PENDING, FULFILLMENT_STOCK)
            ),
        )
        .order_by(models.SupplyShipment.id)
    )).scalars().all()
    for o in rows:
        arrived = await db.scalar(
            select(func.coalesce(func.sum(models.SupplyShipment.qty), 0)).where(
                models.SupplyShipment.parent_shipment_id == o.id,
                models.SupplyShipment.kind == "arrive",
                models.SupplyShipment.voided_at.is_(None),
            )
        )
        if float(arrived or 0) + 1e-9 < float(o.qty or 0):
            return o
    return None


async def _party(db: AsyncSession, contract_id: Optional[int]):
    if not contract_id:
        return None
    c = await db.get(models.SupplyContract, int(contract_id))
    if c is None:
        return None
    cust = await db.get(models.Customer, int(c.customer_id))
    items = (await db.execute(
        select(models.SupplyItem).where(
            models.SupplyItem.contract_id == c.id,
            models.SupplyItem.deleted_at.is_(None),
        )
    )).scalars().all()
    total = sum(float(i.planned_qty or 0) * float(i.unit_price or 0) * (1 + float(i.tax_rate or 0))
                for i in items)
    return {
        "contract_id": int(c.id), "contract_no": c.contract_no,
        "customer_id": int(c.customer_id), "customer_name": cust.name if cust else None,
        "signed_amount": float(c.signed_amount or 0), "execution_amount": round(total, 2),
    }


async def _validate(db: AsyncSession, asset: models.InventoryAsset, target_id: Optional[int]):
    if target_id is None:
        return None, "请选择目标供货合同（v7 不支持“收回未分配”）"
    if asset.status != ASSET_IN_STOCK:
        return None, f"该码状态为「{asset.status}」，只有在库可确认到货"
    if asset.contract_id is not None:
        return None, (
            "该码已归属供货合同，不能直接改归属；如确需换客户，请先作废对应供货到货，"
            "再重新确认到货"
        )
    target = await db.get(models.SupplyContract, int(target_id))
    if target is None:
        return None, "目标供货合同不存在"
    if target.status not in (CONTRACT_DRAFT, CONTRACT_ACTIVE):
        return None, "目标合同状态不是草稿/执行中，不能接收该设备"
    order = await _open_order(db, int(target_id), int(asset.material_id))
    if order is None:
        return None, "目标合同没有该物料、仍有未到货量的「待定/库存销售」供货下单，请先建单"
    return order, None


async def preview(db: AsyncSession, asset: models.InventoryAsset, target_id: Optional[int]):
    order, blocked = await _validate(db, asset, target_id)
    cur = await _party(db, asset.contract_id)
    tgt = await _party(db, target_id)
    return schemas.AssetOwnershipPreview(
        asset_id=int(asset.id), asset_code=asset.asset_code, status=asset.status,
        unit_cost=float(asset.unit_cost or 0), can_change=blocked is None,
        blocked_reason=blocked,
        current=schemas.AssetOwnershipParty(**cur) if cur else None,
        target=schemas.AssetOwnershipParty(**tgt) if tgt else None,
        current_asset_cost_total=0.0, target_asset_cost_total=0.0,
        amount_note=(
            "确认到货即把实物码绑定到目标合同/客户，并生成一张供货到货；"
            "不调整合同清单数量，也不改签订金额。"
        ),
    )


async def apply(
    db: AsyncSession, asset: models.InventoryAsset, target_id: Optional[int],
    *, reason: str, user_id: int,
) -> models.InventoryAsset:
    """确认到货到目标合同；不 commit。"""
    order, blocked = await _validate(db, asset, target_id)
    if blocked:
        raise HTTPException(400, blocked)
    if asset.warehouse_id is None:
        raise HTTPException(400, "该码没有所在仓库，无法确认到货")
    assert target_id is not None
    target = await db.get(models.SupplyContract, int(target_id))
    assert target is not None and order is not None
    item = await db.get(models.SupplyItem, order.item_id)
    if item is None:
        raise HTTPException(400, "供货明细不存在")
    await supply_stock_arrival.create_stock_arrival(
        db, contract=target, item=item, order=order, asset_ids=[int(asset.id)],
        arrival_date=date.today(), warehouse_id=int(asset.warehouse_id),
        user_id=user_id, remark=reason,
    )
    return asset
