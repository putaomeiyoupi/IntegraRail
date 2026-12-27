"""仓库 · 调拨单（R-0336 4B：从 warehouse.py 按域拆出）。"""
from __future__ import annotations

from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from .. import models, schemas
from ..constants import TRANSFER_DRAFT, TRANSFER_SHIPPED, TRANSFER_VOID
from ..database import get_db
from sqlalchemy import delete as sa_delete
from ..helpers import paginate
from ..helpers import paginate_rows
from ..numbering_alloc import allocate_no
from ..deps import get_current_user
from ..money import _d

from .warehouse import (
    _LIKE_ESCAPE, _READ, _WRITE, _ZERO,
    _assert_doc_follows_source, _assert_location_scope, _assert_materials, _assert_movement_type,
    _assert_non_empty, _get_transfer, _get_warehouse, _material_map,
    _name_map, _now, _q4, _recalc_totals,
 escape_like,
)

router = APIRouter()


# ============================== 调拨单 ==============================
async def _transfer_read(db: AsyncSession, o: models.WhTransferOrder, *, with_items: bool = True) -> schemas.TransferRead:
    item = schemas.TransferRead.model_validate(o)
    fw = await db.get(models.Warehouse, o.from_warehouse_id)
    tw = await db.get(models.Warehouse, o.to_warehouse_id)
    item.from_warehouse_name = fw.name if fw else None
    item.to_warehouse_name = tw.name if tw else None
    if with_items:
        rows = (await db.execute(
            select(models.WhTransferItem).where(models.WhTransferItem.order_id == o.id)
            .order_by(models.WhTransferItem.row_no, models.WhTransferItem.id)
        )).scalars().all()
        mats = await _material_map(db, (r.material_id for r in rows))
        locs = await _name_map(db, models.WarehouseLocation,
                               list(r.from_location_id for r in rows) + list(r.to_location_id for r in rows), attr="code")
        item.items = []
        for r in rows:
            m = mats.get(int(r.material_id))
            item.items.append(schemas.TransferItemRead(
                id=r.id, row_no=r.row_no, material_id=r.material_id,
                material_code=m.code if m else None, material_name=m.name if m else None,
                unit=m.unit if m else None,
                from_location_id=r.from_location_id,
                from_location_code=locs.get(int(r.from_location_id)) if r.from_location_id else None,
                to_location_id=r.to_location_id,
                to_location_code=locs.get(int(r.to_location_id)) if r.to_location_id else None,
                qty=float(_d(r.qty)), unit_cost=float(_d(r.unit_cost)), amount=float(_d(r.amount)),
                remark=r.remark,
            ))
    return item


@router.get("/transfers", response_model=List[schemas.TransferRead], dependencies=[Depends(_READ)])
async def list_transfers(
    response: Response,
    status: Optional[str] = Query(None),
    warehouse_id: Optional[int] = Query(None),
    q: Optional[str] = Query(None),
    movement_type: Optional[str] = Query("transfer", description="默认只看仓库调拨；all=全部移动单"),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(models.WhTransferOrder).order_by(models.WhTransferOrder.id.desc())
    if movement_type and movement_type != "all":
        _assert_movement_type(movement_type)
        stmt = stmt.where(models.WhTransferOrder.movement_type == movement_type)
    if status:
        stmt = stmt.where(models.WhTransferOrder.status == status)
    if warehouse_id:
        stmt = stmt.where(or_(models.WhTransferOrder.from_warehouse_id == warehouse_id,
                             models.WhTransferOrder.to_warehouse_id == warehouse_id))
    if q:
        stmt = stmt.where(models.WhTransferOrder.order_no.ilike(
            f"%{escape_like(q.strip())}%", escape=_LIKE_ESCAPE
        ))
    rows = await paginate(db, stmt, response=response, limit=limit, offset=offset, capacity_name="wh_transfer")
    wh = await _name_map(db, models.Warehouse,
                         list(o.from_warehouse_id for o in rows) + list(o.to_warehouse_id for o in rows))
    out = []
    for o in rows:
        it = schemas.TransferRead.model_validate(o)
        it.from_warehouse_name = wh.get(int(o.from_warehouse_id))
        it.to_warehouse_name = wh.get(int(o.to_warehouse_id))
        out.append(it)
    return out


@router.post("/transfers", response_model=schemas.TransferRead, dependencies=[Depends(_WRITE)])
async def create_transfer(payload: schemas.TransferCreate, db: AsyncSession = Depends(get_db),
                          user: models.User = Depends(get_current_user)):
    if payload.from_warehouse_id == payload.to_warehouse_id:
        raise HTTPException(400, "调出仓库与调入仓库不能相同")
    fw = await _get_warehouse(db, payload.from_warehouse_id, must_active=True)
    tw = await _get_warehouse(db, payload.to_warehouse_id, must_active=True)
    if fw.owner_type != models.OWNER_SELF or tw.owner_type != models.OWNER_SELF:
        raise HTTPException(400, "调拨只允许我方仓 → 我方仓；跨所有者请走采购 / 供货 / 移交")
    _assert_non_empty(payload.items)
    await _assert_materials(db, (i.material_id for i in payload.items))
    await _assert_location_scope(db, fw, [(fw.id, i.from_location_id) for i in payload.items])
    await _assert_location_scope(db, tw, [(tw.id, i.to_location_id) for i in payload.items])

    # Low：写端点显式钉住移动类型并校验合法性，不依赖列默认值
    # （仓库模块的 /transfers 只创建 transfer 类移动单）。
    _assert_movement_type("transfer")
    order = models.WhTransferOrder(
        order_no=await allocate_no(db, "WT"),
        from_warehouse_id=payload.from_warehouse_id, to_warehouse_id=payload.to_warehouse_id,
        movement_type="transfer",
        source_type=payload.source_type, source_id=payload.source_id, source_no=payload.source_no,
        status=TRANSFER_DRAFT, total_qty=_ZERO, total_amount=_ZERO, created_by=user.id, remark=payload.remark,
    )
    db.add(order)
    await db.flush()
    objs = []
    for idx, row in enumerate(payload.items, start=1):
        objs.append(models.WhTransferItem(
            order_id=order.id, row_no=idx, material_id=row.material_id,
            from_location_id=row.from_location_id, to_location_id=row.to_location_id,
            qty=_q4(_d(row.qty)), remark=row.remark,
        ))
    db.add_all(objs)
    _recalc_totals(order, objs)
    await db.commit()
    await db.refresh(order)
    return await _transfer_read(db, order)


@router.get("/transfers/{tid}", response_model=schemas.TransferRead, dependencies=[Depends(_READ)])
async def get_transfer(tid: int, db: AsyncSession = Depends(get_db)):
    """移动单详情（**只读，不限 movement_type**）。

    v4 起采购到货 / 供货到货 / 移交都生成移动单，`movement_type` 只是分类标签
    （procurement / delivery / assembly / transfer），结构完全相同。
    合同页的「仓库单号」要能点开看到那张单，故这里不再拒绝非 transfer；
    写端点（`PATCH /transfers/{id}` / 作废）各自仍校验类型与状态。
    """
    order = await _get_transfer(db, tid)
    return await _transfer_read(db, order)


@router.patch("/transfers/{tid}", response_model=schemas.TransferRead, dependencies=[Depends(_WRITE)])
async def update_transfer(tid: int, payload: schemas.TransferUpdate, db: AsyncSession = Depends(get_db)):
    # M8：带 FOR UPDATE 读取并在锁后二次断言草稿态，避免并发改写已过账单据的明细
    order = (await db.execute(
        select(models.WhTransferOrder).where(models.WhTransferOrder.id == tid).with_for_update()
    )).scalar_one_or_none()
    if order is None:
        raise HTTPException(404, "调拨单不存在")
    if order.movement_type != "transfer":  # B5-34：写端点只允许仓库调拨单
        raise HTTPException(400, "只有仓库调拨单可在此修改")
    if order.status != TRANSFER_DRAFT:
        raise HTTPException(400, "只有在途前的草稿调拨单可以修改")
    data = payload.model_dump(exclude_unset=True)
    fw_id = data.get("from_warehouse_id", order.from_warehouse_id)
    tw_id = data.get("to_warehouse_id", order.to_warehouse_id)
    wh_changed = ("from_warehouse_id" in data) or ("to_warehouse_id" in data)
    if fw_id == tw_id:
        raise HTTPException(400, "调出仓库与调入仓库不能相同")
    # M9：改仓后按最终源/目标仓重校验（must_active + owner_type），保存期即报错
    fw = await _get_warehouse(db, fw_id, must_active=True)
    tw = await _get_warehouse(db, tw_id, must_active=True)
    if fw.owner_type != models.OWNER_SELF or tw.owner_type != models.OWNER_SELF:
        raise HTTPException(400, "调拨只允许我方仓 → 我方仓")
    if "from_warehouse_id" in data:
        order.from_warehouse_id = fw_id
    if "to_warehouse_id" in data:
        order.to_warehouse_id = tw_id
    if "remark" in data:
        order.remark = data["remark"]
    items = data.get("items")
    if items is not None:
        rows = [schemas.TransferItemIn(**x) for x in items]
        _assert_non_empty(rows)
        await _assert_materials(db, [r.material_id for r in rows])
        await _assert_location_scope(db, fw, [(fw.id, r.from_location_id) for r in rows])
        await _assert_location_scope(db, tw, [(tw.id, r.to_location_id) for r in rows])
        await db.execute(sa_delete(models.WhTransferItem).where(models.WhTransferItem.order_id == tid))
        objs = []
        for idx, row in enumerate(rows, start=1):
            objs.append(models.WhTransferItem(
                order_id=tid, row_no=idx, material_id=row.material_id,
                from_location_id=row.from_location_id, to_location_id=row.to_location_id,
                qty=_q4(_d(row.qty)), remark=row.remark,
            ))
        db.add_all(objs)
        _recalc_totals(order, objs)
    elif wh_changed:
        # M9：只改仓、没重传明细时，现有明细的库位必须仍属于新的源/目的仓；
        # 否则「草稿能存、过账必炸」—— 保存期就用最终仓重跑库位归属校验。
        existing = (await db.execute(
            select(models.WhTransferItem).where(models.WhTransferItem.order_id == tid)
        )).scalars().all()
        await _assert_location_scope(db, fw, [(fw.id, i.from_location_id) for i in existing])
        await _assert_location_scope(db, tw, [(tw.id, i.to_location_id) for i in existing])
    await db.commit()
    await db.refresh(order)
    return await _transfer_read(db, order)


@router.post("/transfers/{tid}/void", response_model=schemas.TransferRead, dependencies=[Depends(_WRITE)])
async def void_transfer(tid: int, payload: Optional[dict] = None,
                        db: AsyncSession = Depends(get_db)):
    """作废：**仅草稿**。

    已发出（在途）或已接收的调拨单不可撤销：库存已经移动，撤销请创建**反向调拨单**。
    """
    order = await db.get(models.WhTransferOrder, tid, with_for_update=True)
    if order is None:
        raise HTTPException(404, "调拨单不存在")
    if order.movement_type != "transfer":  # B5-34
        raise HTTPException(400, "只有仓库调拨单可在此作废")
    if order.status == TRANSFER_VOID:
        raise HTTPException(400, "该单已作废")
    if order.status != TRANSFER_DRAFT:
        raise HTTPException(
            400,
            "只有草稿可以作废；已发出或已接收的调拨单不可撤销 —— 请创建反向调拨单",
        )
    _assert_doc_follows_source(order, "调拨单")
    order.status = TRANSFER_VOID
    order.voided_at = _now()
    order.void_reason = (payload or {}).get("reason")
    await db.commit()
    await db.refresh(order)
    return await _transfer_read(db, order)


@router.delete("/transfers/{tid}", dependencies=[Depends(_WRITE)])
async def delete_transfer(tid: int, db: AsyncSession = Depends(get_db)):
    order = await _get_transfer(db, tid)
    if order.movement_type != "transfer":  # B5-34
        raise HTTPException(400, "只有仓库调拨单可在此删除")
    if order.status != TRANSFER_DRAFT:
        raise HTTPException(400, "只有草稿状态的调拨单可以删除；已发出请作废")
    _assert_doc_follows_source(order, "调拨单")
    await db.delete(order)
    await db.commit()
    return {"ok": True}


@router.get("/transit", response_model=List[schemas.TransitRow], dependencies=[Depends(_READ)])
async def list_transit(
    response: Response,
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
):
    """在途明细（status=shipped 的调拨单展开，按物料逐行）。"""
    stmt = (
        select(models.WhTransferItem, models.WhTransferOrder, models.Material)
        .join(models.WhTransferOrder, models.WhTransferOrder.id == models.WhTransferItem.order_id)
        .join(models.Material, models.Material.id == models.WhTransferItem.material_id)
        .where(models.WhTransferOrder.status == TRANSFER_SHIPPED)
        .order_by(models.WhTransferOrder.id.desc())
    )
    all_rows = (await db.execute(stmt)).all()
    rows = paginate_rows(all_rows, response=response, limit=limit, offset=offset)
    wh = await _name_map(db, models.Warehouse,
                         list(o.from_warehouse_id for _i, o, _m in rows) +
                         list(o.to_warehouse_id for _i, o, _m in rows))
    return [
        schemas.TransitRow(
            order_id=o.id, order_no=o.order_no,
            from_warehouse_id=o.from_warehouse_id, from_warehouse_name=wh.get(int(o.from_warehouse_id), ""),
            to_warehouse_id=o.to_warehouse_id, to_warehouse_name=wh.get(int(o.to_warehouse_id), ""),
            material_id=it.material_id, material_code=m.code, material_name=m.name, unit=m.unit,
            qty=float(_d(it.qty)), amount=float(_d(it.amount)), shipped_at=o.shipped_at,
        )
        for it, o, m in rows
    ]
