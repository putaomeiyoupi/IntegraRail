"""仓库 · 疑似重复核实（R-0336 4B：从 warehouse.py 按域拆出）。"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from ..database import get_db
from ..money import _d
from ..deps import get_current_user
from .warehouse import (
    _READ, _WRITE, _now,
)

router = APIRouter()


@router.get("/overlap-candidates", response_model=schemas.OverlapCandidateOut,
            dependencies=[Depends(_READ)])
async def list_overlap_candidates(
    status: Optional[str] = Query(None, description="pending/duplicate/both_ok；缺省全部"),
    limit: int = Query(200, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
):
    """疑似重复候选（R-0328 / 方案 v2.1 §7.4）。

    判据（只查询、不阻断）：同仓 + 同物料 + 一 auto 一 manual + 数量相同 +
    时间差 ≤ `warehouse.overlap_window_days`（默认 7）。

    **为什么不做入口拦截**：拦截会逼现场为了把货入进去去造假单据；而且「真有两批货」
    是很常见的情况，一律 400 等于把正常业务也拦了。这里只负责「让它浮出来」。
    """
    row = await db.get(models.AppSetting, "warehouse.overlap_window_days")
    try:
        window = int(str(row.value).strip()) if row else 7
        window = window if 0 < window <= 365 else 7
    except (TypeError, ValueError):
        window = 7

    rows = (await db.execute(text("""
        SELECT a.id AS auto_id, m.id AS manual_id, a.warehouse_id, a.material_id,
               a.qty_delta, a.doc_no AS auto_doc_no, m.doc_no AS manual_doc_no,
               a.occurred_at AS auto_at, m.occurred_at AS manual_at,
               COALESCE(r.status, 'pending') AS status, r.note
          FROM stock_moves a
          JOIN stock_moves m
            ON m.warehouse_id = a.warehouse_id
           AND m.material_id  = a.material_id
           AND m.entry_origin = 'manual'
           AND abs(m.qty_delta - a.qty_delta) < 1e-9
           AND abs(EXTRACT(EPOCH FROM (m.occurred_at - a.occurred_at))) <= :win * 86400
          LEFT JOIN stock_overlap_reviews r
                 ON r.move_id_auto = a.id AND r.move_id_manual = m.id
         WHERE a.entry_origin = 'auto'
           AND a.qty_delta > 0
           AND (CAST(:status AS VARCHAR) IS NULL OR COALESCE(r.status, 'pending') = :status)
         ORDER BY a.occurred_at DESC
         LIMIT :lim
    """), {"win": window, "status": status, "lim": limit})).all()

    whmap = {}
    for w in (await db.execute(select(models.Warehouse))).scalars().all():
        whmap[int(w.id)] = w.name
    matmap = {}
    for m in (await db.execute(select(models.Material))).scalars().all():
        matmap[int(m.id)] = m.name

    out = []
    for r in rows:
        out.append(schemas.OverlapCandidateRow(
            auto_move_id=int(r.auto_id), manual_move_id=int(r.manual_id),
            warehouse_id=int(r.warehouse_id), warehouse_name=whmap.get(int(r.warehouse_id)),
            material_id=int(r.material_id), material_name=matmap.get(int(r.material_id)),
            qty=float(_d(r.qty_delta)),
            auto_doc_no=r.auto_doc_no, manual_doc_no=r.manual_doc_no,
            auto_at=r.auto_at, manual_at=r.manual_at,
            status=r.status, note=r.note,
        ))
    return schemas.OverlapCandidateOut(window_days=window, rows=out)


@router.post("/overlap-candidates/{auto_id}/{manual_id}/review",
             response_model=schemas.OverlapCandidateRow, dependencies=[Depends(_WRITE)])
async def review_overlap_candidate(
    auto_id: int, manual_id: int, payload: schemas.OverlapReviewIn,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """登记核实结论（幂等：同一对反复核实只更新结论）。

    `duplicate` = 确认重复（**应开反向单冲减**，本接口不代开 —— 冲减是账务动作，需人工确认）；
    `both_ok`   = 确认是两批货；`pending` = 暂不处理（下次复查仍会出现）。
    """
    a = await db.get(models.StockMove, auto_id)
    m = await db.get(models.StockMove, manual_id)
    if a is None or m is None:
        raise HTTPException(404, "流水不存在")
    if a.warehouse_id != m.warehouse_id or a.material_id != m.material_id:
        raise HTTPException(400, "两条流水不是同仓同物料，不构成疑似重复")

    row = (await db.execute(select(models.StockOverlapReview).where(
        models.StockOverlapReview.move_id_auto == auto_id,
        models.StockOverlapReview.move_id_manual == manual_id,
    ))).scalars().first()
    if row is None:
        row = models.StockOverlapReview(move_id_auto=auto_id, move_id_manual=manual_id)
        db.add(row)
    row.status = payload.status
    row.note = payload.note
    row.reviewed_by = user.id
    row.reviewed_at = _now()
    await db.commit()
    await db.refresh(row)

    return schemas.OverlapCandidateRow(
        auto_move_id=auto_id, manual_move_id=manual_id,
        warehouse_id=int(a.warehouse_id), material_id=int(a.material_id),
        qty=float(_d(a.qty_delta)),
        auto_doc_no=a.doc_no, manual_doc_no=m.doc_no,
        auto_at=a.occurred_at, manual_at=m.occurred_at,
        status=row.status, note=row.note,
    )


