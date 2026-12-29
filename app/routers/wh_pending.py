"""仓库 · 数量物料「待检量」台账（2026-12-28 走查 M-15）。

口径
----
- 数量记账物料「客户退回」处置选「待检」时，退回数量不进入可用库存，而是记入
  `stock_balances.pending_qty / pending_amount`（待检量）；待检货不能被出库/调拨/
  组装/预留消耗（那些路径只读可用 `qty`）。
- 检验合格后在这里「放行」：待检量 → 可用库存（统一动作 `pending_release`：
  扣待检台账 + `stock_in` 写可用余额与 `stock_moves`，biz_type=`inspect_release`）。
- `GET /stock/pending/logs`：待检量台账流水（append-only，只增不改）。
"""
from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from ..database import get_db
from ..deps import get_current_user
from ..inventory_actions import pending_release
from ..money import _d
from .warehouse import (
    _MOVE_BIZ_LABELS, _POST, _READ, _WRITE, _assert_materials,
    _assert_self_warehouse, _get_warehouse, _name_map,
)

router = APIRouter()


@router.get("/stock/pending/logs", response_model=List[schemas.StockPendingLogRead],
            dependencies=[Depends(_READ)])
async def list_pending_logs(
    warehouse_id: Optional[int] = Query(None),
    material_id: Optional[int] = Query(None),
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
):
    """待检量台账流水（最新在前）。按仓 + 物料查某一行待检量的进出历史。"""
    stmt = (
        select(models.StockPendingLog)
        .order_by(models.StockPendingLog.id.desc())
        .limit(limit)
    )
    if warehouse_id:
        stmt = stmt.where(models.StockPendingLog.warehouse_id == int(warehouse_id))
    if material_id:
        stmt = stmt.where(models.StockPendingLog.material_id == int(material_id))
    rows = (await db.execute(stmt)).scalars().all()
    ops = await _name_map(db, models.User, (r.operator_id for r in rows), attr="full_name")
    return [
        schemas.StockPendingLogRead(
            id=int(r.id), warehouse_id=int(r.warehouse_id), material_id=int(r.material_id),
            biz_type=r.biz_type,
            biz_label=_MOVE_BIZ_LABELS.get(r.biz_type, r.biz_type),
            qty_delta=float(_d(r.qty_delta)), amount_delta=float(_d(r.amount_delta)),
            unit_cost=float(_d(r.unit_cost)),
            balance_qty=float(_d(r.balance_qty)), balance_amount=float(_d(r.balance_amount)),
            doc_type=r.doc_type, doc_id=r.doc_id, doc_no=r.doc_no, doc_item_id=r.doc_item_id,
            remark=r.remark,
            operator_id=r.operator_id,
            operator_name=ops.get(int(r.operator_id)) if r.operator_id else None,
            occurred_at=r.occurred_at,
        )
        for r in rows
    ]


@router.post("/stock/pending/release", response_model=schemas.PendingReleaseRead,
             dependencies=[Depends(_WRITE), Depends(_POST)])
async def release_pending_stock(
    payload: schemas.PendingReleaseIn,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """检验放行：把指定仓/物料的待检量按数量转入可用库存（过账级动作）。

    权限 = `warehouse:write` + `warehouse:post`（与退回一步过账同口径）。
    只允许自有仓（与客户退回一脉相承）；数量不能超过当前待检量。
    """
    wh = await _get_warehouse(db, payload.warehouse_id, must_active=True)
    _assert_self_warehouse(wh, "检验放行")
    await _assert_materials(db, [payload.material_id])
    res = await pending_release(
        db, warehouse=wh, material_id=int(payload.material_id), qty=payload.qty,
        user_id=user.id, remark=(payload.remark or "").strip() or None,
    )
    await db.commit()
    return schemas.PendingReleaseRead(
        warehouse_id=int(wh.id), material_id=int(payload.material_id),
        released_qty=float(res.qty), released_amount=float(res.amount),
        unit_cost=float(res.unit_cost),
        pending_qty=float(res.pending_qty), pending_amount=float(res.pending_amount),
        available_qty=float(res.available_qty), available_amount=float(res.available_amount),
    )
