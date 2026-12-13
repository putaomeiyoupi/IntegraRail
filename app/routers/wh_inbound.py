"""仓库 · 入库单（R-0336 4B：从 warehouse.py 按域拆出）。"""
from __future__ import annotations

from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from .. import models, schemas
from ..constants import DOC_DRAFT, DOC_POSTED, DOC_VOID
from ..database import get_db
from sqlalchemy import delete as sa_delete
from .. import asset_service
from .. import warehouse_links as links
from ..helpers import paginate
from ..warehouse_movement import apply_in as _apply_in
from decimal import Decimal
from sqlalchemy.exc import IntegrityError
from ..numbering_alloc import allocate_no
from ..deps import get_current_user
from ..money import _d
from ..warehouse_movement import (
    set_balance as _set_balance,
    apply_in as _apply_in,
    lock_balances_sorted as _lock_balances_sorted,
)

from .warehouse import (
    _assert_doc_follows_source,
    _LIKE_ESCAPE, _POST, _READ, _WRITE,
    _ZERO, _assert_location_scope, _assert_materials,
 _assert_non_empty, _assert_self_warehouse, _ensure_balance_rows,
    _get_inbound, _get_warehouse,
    _lock_balance, _material_map, _name_map, _now,
    _q2, _q4, _q6, _recalc_totals,
    _write_move, escape_like,
)

router = APIRouter()


# ============================== 入库单 ==============================
def _inbound_amount(row: schemas.InboundItemIn) -> Decimal:
    return _q2(_d(row.qty) * _d(row.unit_price))


async def _inbound_read(db: AsyncSession, o: models.WhInboundOrder, *, with_items: bool = True) -> schemas.InboundRead:
    item = schemas.InboundRead.model_validate(o)
    wh = await db.get(models.Warehouse, o.warehouse_id)
    item.warehouse_name = wh.name if wh else None
    if o.supplier_id:
        sup = await db.get(models.Supplier, o.supplier_id)
        item.supplier_name = sup.name if sup else None
    if o.posted_by:
        u = await db.get(models.User, o.posted_by)
        item.posted_by_name = u.full_name if u else None
    if with_items:
        rows = (await db.execute(
            select(models.WhInboundItem).where(models.WhInboundItem.order_id == o.id)
            .order_by(models.WhInboundItem.row_no, models.WhInboundItem.id)
        )).scalars().all()
        mats = await _material_map(db, (r.material_id for r in rows))
        locs = await _name_map(db, models.WarehouseLocation, (r.location_id for r in rows), attr="code")
        item.items = []
        for r in rows:
            m = mats.get(int(r.material_id))
            item.items.append(schemas.InboundItemRead(
                id=r.id, row_no=r.row_no, material_id=r.material_id,
                material_code=m.code if m else None, material_name=m.name if m else None,
                unit=m.unit if m else None,
                location_id=r.location_id, location_code=locs.get(int(r.location_id)) if r.location_id else None,
                qty=float(_d(r.qty)), unit_price=float(_d(r.unit_price)), amount=float(_d(r.amount)),
                remark=r.remark,
            ))
    return item


@router.get("/inbound", response_model=List[schemas.InboundRead], dependencies=[Depends(_READ)])
async def list_inbound(
    response: Response,
    warehouse_id: Optional[int] = Query(None),
    status: Optional[str] = Query(None),
    biz_type: Optional[str] = Query(None),
    q: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(models.WhInboundOrder).order_by(models.WhInboundOrder.id.desc())
    if warehouse_id:
        stmt = stmt.where(models.WhInboundOrder.warehouse_id == warehouse_id)
    if status:
        stmt = stmt.where(models.WhInboundOrder.status == status)
    if biz_type:
        stmt = stmt.where(models.WhInboundOrder.biz_type == biz_type)
    if q:
        kw = f"%{escape_like(q.strip())}%"
        stmt = stmt.where(or_(models.WhInboundOrder.order_no.ilike(kw, escape=_LIKE_ESCAPE),
                             models.WhInboundOrder.source_no.ilike(kw, escape=_LIKE_ESCAPE)))
    rows = await paginate(db, stmt, response=response, limit=limit, offset=offset, capacity_name="wh_inbound")
    wh = await _name_map(db, models.Warehouse, (o.warehouse_id for o in rows))
    sup = await _name_map(db, models.Supplier, (o.supplier_id for o in rows))
    usr = await _name_map(db, models.User, (o.posted_by for o in rows), attr="full_name")
    out = []
    for o in rows:
        it = schemas.InboundRead.model_validate(o)
        it.warehouse_name = wh.get(int(o.warehouse_id))
        it.supplier_name = sup.get(int(o.supplier_id)) if o.supplier_id else None
        it.posted_by_name = usr.get(int(o.posted_by)) if o.posted_by else None
        out.append(it)
    return out


async def _assert_no_duplicate_source(
    db: AsyncSession, source_type: Optional[str], source_id: Optional[int],
) -> None:
    """手工建单携带来源时，先按「未作废」口径查重。

    与 `from-*` 生成端点的幂等语义**故意不同**：那边重复调用返回已有单据（按钮重试无感）；
    这边是用户手填的表单，静默返回别人的单会让人以为「我这次填的生效了」，
    所以明确 400 并给出单号，让人去列表里找。
    """
    if not source_type or not source_id:
        return
    hit = await links.find_live_doc(db, source_type, source_id)
    if hit is None:
        return
    kind, doc = hit
    raise HTTPException(
        400,
        f"该来源已生成{links.doc_label(kind)} {doc.order_no}（{links.status_label(doc.status)}）："
        f"请勿重复生成；如需修改请直接编辑该单",
    )


@router.post("/inbound", response_model=schemas.InboundRead, dependencies=[Depends(_WRITE)])
async def create_inbound(payload: schemas.InboundCreate, db: AsyncSession = Depends(get_db),
                         user: models.User = Depends(get_current_user)):
    wh = await _get_warehouse(db, payload.warehouse_id, must_active=True)
    _assert_self_warehouse(wh, "手工入库")
    _assert_non_empty(payload.items)
    mats = await _assert_materials(db, (i.material_id for i in payload.items))
    await _assert_location_scope(db, wh, [(payload.warehouse_id, i.location_id) for i in payload.items])
    if payload.supplier_id and await db.get(models.Supplier, payload.supplier_id) is None:
        raise HTTPException(404, "供应商不存在")
    # 与 `uq_wio_source_live` 同口径预检：否则「候选列表看到已生成草稿的到货 → 再建一次」直接 500
    await _assert_no_duplicate_source(db, payload.source_type, payload.source_id)

    for idx, row in enumerate(payload.items, start=1):
        amt = _inbound_amount(row)
        if amt < 0:
            raise HTTPException(400, f"第 {idx} 行金额为负，请检查数量与单价")

    order = models.WhInboundOrder(
        order_no=await allocate_no(db, "WI"),
        warehouse_id=payload.warehouse_id,
        biz_type=payload.biz_type,
        source_type=payload.source_type,
        source_id=payload.source_id,
        source_no=payload.source_no,
        supplier_id=payload.supplier_id,
        status=DOC_DRAFT,
        total_qty=_ZERO,
        total_amount=_ZERO,
        applicant_id=user.id,
        created_by=user.id,
        remark=payload.remark,
    )
    db.add(order)
    await db.flush()
    objs = []
    for idx, row in enumerate(payload.items, start=1):
        objs.append(models.WhInboundItem(
            order_id=order.id, row_no=idx, material_id=row.material_id, location_id=row.location_id,
            qty=_q4(_d(row.qty)), unit_price=_q6(_d(row.unit_price)), amount=_inbound_amount(row),
            remark=row.remark,
        ))
    db.add_all(objs)
    _recalc_totals(order, objs)
    try:
        await db.commit()
    except IntegrityError:
        # 并发双击：预检都通过，靠 `uq_wio_source_live` 兜住；回滚后给出可读原因（而不是 500 约束名）
        await db.rollback()
        hit = (await links.find_live_doc(db, payload.source_type, payload.source_id)
               if payload.source_type and payload.source_id else None)
        if hit is not None:
            kind, doc = hit
            raise HTTPException(
                400,
                f"并发提交：该来源已生成{links.doc_label(kind)} {doc.order_no}，请勿重复生成",
            )
        raise
    await db.refresh(order)
    return await _inbound_read(db, order)


@router.get("/inbound/{oid}", response_model=schemas.InboundRead, dependencies=[Depends(_READ)])
async def get_inbound(oid: int, db: AsyncSession = Depends(get_db)):
    return await _inbound_read(db, await _get_inbound(db, oid))


@router.patch("/inbound/{oid}", response_model=schemas.InboundRead, dependencies=[Depends(_WRITE)])
async def update_inbound(oid: int, payload: schemas.InboundUpdate, db: AsyncSession = Depends(get_db)):
    # M8：带 FOR UPDATE 读取并在锁后二次断言草稿态，避免并发改写已过账单据的明细
    order = (await db.execute(
        select(models.WhInboundOrder).where(models.WhInboundOrder.id == oid).with_for_update()
    )).scalar_one_or_none()
    if order is None:
        raise HTTPException(404, "入库单不存在")
    if order.status != DOC_DRAFT:
        raise HTTPException(400, "只有草稿状态的入库单可以修改")
    data = payload.model_dump(exclude_unset=True)
    if data.get("supplier_id") and await db.get(models.Supplier, data["supplier_id"]) is None:
        raise HTTPException(404, "供应商不存在")
    # 草稿可改仓：自动生成的单不允许单独作废，若不能改仓，选错仓就成了死路。
    new_wh = None
    if data.get("warehouse_id") and data["warehouse_id"] != order.warehouse_id:
        new_wh = await _get_warehouse(db, data["warehouse_id"], must_active=True)
    wh = new_wh or await _get_warehouse(db, order.warehouse_id, must_active=True)
    _assert_self_warehouse(wh, "手工入库")
    if "remark" in data:
        order.remark = data["remark"]
    if "supplier_id" in data:
        order.supplier_id = data["supplier_id"]

    items = data.get("items")
    if items is not None:
        rows = [schemas.InboundItemIn(**x) for x in items]
        _assert_non_empty(rows)
        if order.source_id:
            # 自动生成的单：物料 / 数量 / 单价必须与来源一致（生成时是快照，这里只能保证「与当前值一致」，
            # 两者合起来才等于「与来源一致」）。只允许调整库位与备注。
            cur = (await db.execute(
                select(models.WhInboundItem).where(models.WhInboundItem.order_id == oid)
            )).scalars().all()
            old_sig = sorted((int(i.material_id), str(_q4(i.qty)), str(_q6(i.unit_price))) for i in cur)
            new_sig = sorted((int(r.material_id), str(_q4(_d(r.qty))), str(_q6(_d(r.unit_price)))) for r in rows)
            if old_sig != new_sig:
                raise HTTPException(
                    400,
                    "该入库单由业务单据自动生成：物料、数量、单价必须与来源一致，不能修改；"
                    "可调整仓库、库位与备注，整笔变化请作废来源单据后重录",
                )
        await _assert_materials(db, [r.material_id for r in rows])
        await _assert_location_scope(db, wh, [(wh.id, r.location_id) for r in rows])
        await db.execute(sa_delete(models.WhInboundItem).where(models.WhInboundItem.order_id == oid))
        objs = []
        for idx, row in enumerate(rows, start=1):
            amt = _inbound_amount(row)
            objs.append(models.WhInboundItem(
                order_id=oid, row_no=idx, material_id=row.material_id, location_id=row.location_id,
                qty=_q4(_d(row.qty)), unit_price=_q6(_d(row.unit_price)), amount=amt, remark=row.remark,
            ))
        db.add_all(objs)
        await db.flush()
        # ⚠️ R-0320 删除了一段错放的代码：这里原本有「草稿改明细时同步资产关联」，
        #   是从**出库单**复制过来的 —— 但入库单的 `InboundItemIn` 没有 `asset_ids` 字段，
        #   `row.asset_ids` 一执行就 AttributeError（500）。入库的资产是过账时由
        #   `allocate_assets_for_inbound` 生成的，草稿阶段无资产可同步。
        _recalc_totals(order, objs)
    elif new_wh is not None:
        # 只改仓、不改明细：现有明细的库位必须属于新仓
        existing = (await db.execute(
            select(models.WhInboundItem).where(models.WhInboundItem.order_id == oid)
        )).scalars().all()
        await _assert_location_scope(db, wh, [(wh.id, i.location_id) for i in existing])
    if new_wh is not None:
        order.warehouse_id = new_wh.id
    await db.commit()
    await db.refresh(order)
    return await _inbound_read(db, order)


@router.post("/inbound/{oid}/post", response_model=schemas.InboundRead, dependencies=[Depends(_POST)])
async def post_inbound(oid: int, db: AsyncSession = Depends(get_db),
                       user: models.User = Depends(get_current_user)):
    """过账：写库存（同事务内 流水 + 余额）。只允许草稿。

    ⚠️ 闸门是 ``warehouse:post`` 而**不是** ``warehouse:write``（R-0261）：
    制单与过账分离是内控要求，能建单的人不能自己把单变成库存变动。
    """
    order = await db.get(models.WhInboundOrder, oid, with_for_update=True)
    if order is None:
        raise HTTPException(404, "入库单不存在")
    if order.status != DOC_DRAFT:
        raise HTTPException(400, f"当前状态（{order.status}）不能过账")
    items = (await db.execute(
        select(models.WhInboundItem).where(models.WhInboundItem.order_id == oid)
        .order_by(models.WhInboundItem.row_no, models.WhInboundItem.id)
    )).scalars().all()
    _assert_non_empty(items, "入库明细")

    wh = await _get_warehouse(db, order.warehouse_id, must_active=True)
    _assert_self_warehouse(wh, "手工入库")
    mats = await _assert_materials(db, (i.material_id for i in items))
    await _assert_location_scope(db, wh, [(order.warehouse_id, i.location_id) for i in items])

    await _ensure_balance_rows(db, order.warehouse_id, [(i.material_id, i.location_id) for i in items])
    # M3：按 (warehouse_id, material_id, location_id) 排序预锁，防并发交叉单死锁
    await _lock_balances_sorted(
        db, [(order.warehouse_id, int(i.material_id), i.location_id) for i in items]
    )
    for it in items:
        bal = await _lock_balance(db, order.warehouse_id, it.material_id, it.location_id)
        qty = _q4(it.qty)
        amount = _q2(it.amount)
        new_qty, new_amount = _apply_in(bal, qty, amount)
        _set_balance(bal, new_qty, new_amount)
        await _write_move(
            db, warehouse_id=order.warehouse_id, location_id=it.location_id, material_id=it.material_id,
            biz_type={
                "purchase_in": "in_purchase", "return_in": "in_return", "other_in": "in_other",
            }.get(order.biz_type, "in_other"),
            qty_delta=qty, amount_delta=amount, unit_cost=_q6(it.unit_price),
            balance_qty=new_qty, balance_amount=new_amount,
            user_id=user.id, doc_type="inbound", doc_id=order.id, doc_no=order.order_no,
            doc_item_id=it.id, source_type=order.source_type, source_id=order.source_id,
            source_no=order.source_no,
            remark=f"入库单 {order.order_no} 过账",
        )
        # R-0291 P2：手工入库建码（仅自有仓；外部仓是台账，不建实物资产）
        if wh.owner_type == models.OWNER_SELF:
            await asset_service.allocate_assets_for_inbound(
                db, material_id=it.material_id, warehouse_id=order.warehouse_id,
                location_id=it.location_id, qty=qty, unit_cost=_q6(it.unit_price),
                doc_type="inbound", doc_id=order.id, doc_item_id=it.id,
            )

    order.status = DOC_POSTED
    order.posted_by = user.id
    order.posted_at = _now()
    _recalc_totals(order, items)
    await db.commit()
    await db.refresh(order)
    return await _inbound_read(db, order)


@router.post("/inbound/{oid}/void", response_model=schemas.InboundRead, dependencies=[Depends(_WRITE)])
async def void_inbound(oid: int, payload: Optional[dict] = None,
                       db: AsyncSession = Depends(get_db)):
    """作废：**仅草稿**。

    已过账的入库单不可撤销（2026-11-06 定调）：货已入库，退货 / 返修是另一条业务链路，
    不能用「作废」把库存与单据一起抹掉。需要纠正时请开**反向出库**单据冲抵，再重新录入；
    盘点调整只处理账实差异，不是纠错手段。
    """
    order = await db.get(models.WhInboundOrder, oid, with_for_update=True)
    if order is None:
        raise HTTPException(404, "入库单不存在")
    if order.status == DOC_VOID:
        raise HTTPException(400, "该单已作废")
    if order.status != DOC_DRAFT:
        raise HTTPException(
            400,
            "只有草稿可以作废；已过账的入库单不可撤销 —— "
            "退货/返修请开反向出库单；录错了同样用反向单据冲抵后重新录入"
            "（盘点只处理账实差异，不用于纠正录错）",
        )
    _assert_doc_follows_source(order, "入库单")
    order.status = DOC_VOID
    order.voided_at = _now()
    order.void_reason = (payload or {}).get("reason")
    await db.commit()
    await db.refresh(order)
    return await _inbound_read(db, order)


@router.delete("/inbound/{oid}", dependencies=[Depends(_WRITE)])
async def delete_inbound(oid: int, db: AsyncSession = Depends(get_db)):
    order = await _get_inbound(db, oid)
    if order.status != DOC_DRAFT:
        raise HTTPException(400, "只有草稿状态的入库单可以删除；已过账请作废")
    _assert_doc_follows_source(order, "入库单")
    await db.delete(order)
    await db.commit()
    return {"ok": True}


