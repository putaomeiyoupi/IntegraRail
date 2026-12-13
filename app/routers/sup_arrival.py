"""供货 · 到货来源（R-0336 4B：从 supply.py 按域拆出）。"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

# R-0320：Decimal 与 float 直接比较会让 mypy 推断退化，也违反金额精度纪律（§⑱）
from typing import List
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import get_db
from .. import models, schemas
from ..contract_acl import make_contract_dep

router = APIRouter(prefix="/supply-contracts", tags=["供货合同管理"])


@router.get("/{cid}/shipments/{sid}/arrival-sources",
            response_model=List[schemas.SupplyArrivalSourceRead],
            dependencies=[Depends(make_contract_dep("supply:read"))])
async def list_arrival_sources(
    cid: int,
    sid: int,
    db: AsyncSession = Depends(get_db),
):
    """v6：某条供货到货由哪些**采购到货**自动反推而来（到货详情「来源」展示）。

    替代 P4a 的 `/arrival-claims` 读端点：
    - 自动反推生成的到货单 ⇒ 每行一张来源采购到货，含本次消费件数与每套用量快照；
    - 纯供货（无采购来源）手工录入的到货单 ⇒ 返回空列表，是合法形态。
    """
    ship = await db.get(models.SupplyShipment, sid)
    if ship is None or ship.contract_id != cid:
        raise HTTPException(status_code=404, detail="供货单据不存在")

    rows = (await db.execute(
        select(
            models.SupplyArrivalSource.id,
            models.SupplyArrivalSource.purchase_arrival_id,
            models.PurchaseContract.contract_no,
            models.PurchaseArrival.arrival_no,
            models.Material.code,
            models.Material.name,
            models.Material.spec,
            models.PurchaseItem.unit,
            models.SupplyArrivalSource.qty_pieces,
            models.SupplyArrivalSource.qty_per_snapshot,
        )
        .join(models.PurchaseArrival,
              models.PurchaseArrival.id == models.SupplyArrivalSource.purchase_arrival_id)
        .join(models.PurchaseContract,
              models.PurchaseContract.id == models.PurchaseArrival.contract_id)
        .join(models.PurchaseItem,
              models.PurchaseItem.id == models.PurchaseArrival.item_id)
        .join(models.Material, models.Material.id == models.PurchaseItem.material_id)
        .where(models.SupplyArrivalSource.supply_shipment_id == sid)
        .order_by(models.SupplyArrivalSource.id)
    )).all()
    return [
        schemas.SupplyArrivalSourceRead(
            id=int(r.id),
            purchase_arrival_id=int(r.purchase_arrival_id),
            purchase_contract_no=r.contract_no,
            arrival_no=r.arrival_no,
            material_code=r.code,
            name=r.name,
            spec=r.spec,
            unit=r.unit,
            qty_pieces=float(r.qty_pieces or 0),
            qty_per_snapshot=float(r.qty_per_snapshot or 0),
        )
        for r in rows
    ]
