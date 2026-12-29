"""仓库 · 盘点单（R-0336 4B：从 warehouse.py 按域拆出）。"""
from __future__ import annotations

from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import func, select, delete as sa_delete
from sqlalchemy.ext.asyncio import AsyncSession
from .. import models, schemas
from ..constants import ASSET_IN_STOCK, STOCKTAKE_COUNTING, STOCKTAKE_DRAFT, STOCKTAKE_POSTED, STOCKTAKE_RECHECK, STOCKTAKE_VOID
from ..database import get_db
from ..export_xlsx import build_stocktake_xlsx, xlsx_response
from ..helpers import paginate
from ..warehouse_movement import avg_cost as _avg_cost, lock_balances_sorted as _lock_balances_sorted
from decimal import Decimal
from fastapi.concurrency import run_in_threadpool
from ..numbering_alloc import allocate_no
from ..deps import get_current_user
from ..money import _d
from ..inventory_actions import stock_adjust

from .warehouse import (
    _ADJUST, _READ, _WRITE, _ZERO,
    _assert_location_scope, _assert_self_warehouse, _get_stocktake,
    _get_warehouse, _lock_balance, _material_map, _name_map,
    _now, _q2, _q4, _q6,
)

router = APIRouter()


# ============================== 盘点单 ==============================
async def _stocktake_read(db: AsyncSession, o: models.WhStocktakeOrder, *, with_items: bool = True) -> schemas.StocktakeRead:
    item = schemas.StocktakeRead.model_validate(o)
    wh = await db.get(models.Warehouse, o.warehouse_id)
    item.warehouse_name = wh.name if wh else None
    item.location_enabled = bool(getattr(wh, "location_enabled", False))
    if with_items:
        rows = (await db.execute(
            select(models.WhStocktakeItem).where(models.WhStocktakeItem.order_id == o.id)
            .order_by(models.WhStocktakeItem.id)
        )).scalars().all()
        mats = await _material_map(db, (r.material_id for r in rows))
        locs = await _name_map(db, models.WarehouseLocation, (r.location_id for r in rows), attr="code")
        item.items = []
        for r in rows:
            m = mats.get(int(r.material_id))
            item.items.append(schemas.StocktakeItemRead(
                id=r.id, material_id=r.material_id,
                material_code=m.code if m else None, material_name=m.name if m else None,
                unit=m.unit if m else None,
                location_id=r.location_id, location_code=locs.get(int(r.location_id)) if r.location_id else None,
                book_qty=float(_d(r.book_qty)), book_amount=float(_d(r.book_amount)),
                book_avg_cost=float(_d(r.book_avg_cost)),
                count_qty=float(_d(r.count_qty)) if r.count_qty is not None else None,
                recheck_qty=float(_d(r.recheck_qty)) if r.recheck_qty is not None else None,
                final_qty=float(_d(r.final_qty)) if r.final_qty is not None else None,
                diff_qty=float(_d(r.diff_qty)), diff_amount=float(_d(r.diff_amount)),
                diff_reason=r.diff_reason, remark=r.remark,
            ))
    return item


def _stocktake_diff(book_qty: Decimal, book_amount: Decimal, book_avg: Decimal, final_qty: Decimal) -> tuple[Decimal, Decimal]:
    """盘点差异金额：按**账面加权单价**折算；盘到 0 时冲掉全部账面金额（尾差归零）。"""
    diff_qty = _q4(final_qty - book_qty)
    if final_qty == 0:
        return diff_qty, _q2(-book_amount)
    return diff_qty, _q2(diff_qty * book_avg)


@router.get("/stocktakes", response_model=List[schemas.StocktakeRead], dependencies=[Depends(_READ)])
async def list_stocktakes(
    response: Response,
    warehouse_id: Optional[int] = Query(None),
    status: Optional[str] = Query(None),
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(models.WhStocktakeOrder).order_by(models.WhStocktakeOrder.id.desc())
    if warehouse_id:
        stmt = stmt.where(models.WhStocktakeOrder.warehouse_id == warehouse_id)
    if status:
        stmt = stmt.where(models.WhStocktakeOrder.status == status)
    rows = await paginate(db, stmt, response=response, limit=limit, offset=offset, capacity_name="wh_stocktake")
    wh = await _name_map(db, models.Warehouse, (o.warehouse_id for o in rows))
    wh_loc = await _name_map(db, models.Warehouse, (o.warehouse_id for o in rows), attr="location_enabled")
    out = []
    for o in rows:
        it = schemas.StocktakeRead.model_validate(o)
        it.warehouse_name = wh.get(int(o.warehouse_id))
        it.location_enabled = bool(wh_loc.get(int(o.warehouse_id)))
        out.append(it)
    return out


@router.post("/stocktakes", response_model=schemas.StocktakeRead, dependencies=[Depends(_WRITE)])
async def create_stocktake(payload: schemas.StocktakeCreate, db: AsyncSession = Depends(get_db),
                           user: models.User = Depends(get_current_user)):
    wh = await _get_warehouse(db, payload.warehouse_id, must_active=True)
    _assert_self_warehouse(wh, "盘点", allow_virtual=False)
    if payload.scope_type == "partial" and not payload.material_ids and not payload.location_ids:
        raise HTTPException(400, "按范围盘点时，至少选择一项物料或库位")
    if payload.location_ids:
        await _assert_location_scope(db, wh, [(wh.id, lid) for lid in payload.location_ids])
    order = models.WhStocktakeOrder(
        order_no=await allocate_no(db, "WS"),
        warehouse_id=payload.warehouse_id, status=STOCKTAKE_DRAFT, scope_type=payload.scope_type,
        total_items=0, diff_items=0, created_by=user.id, remark=payload.remark,
    )
    db.add(order)
    await db.commit()
    await db.refresh(order)
    # 范围条件随身存一份（JSON 不落库：partial 的筛选条件在 start 时由前端再次提交，
    # 避免"建单时选的范围"与"实际冻结的快照"两份真源）
    item = await _stocktake_read(db, order)
    return item


async def _has_serial_assets(db: AsyncSession, warehouse_id: int, scope) -> bool:
    """该盘点范围（全仓 / 部分物料）内是否存在在仓一物一码资产（B5-24：真源是资产台账）。"""
    stmt = select(func.count()).select_from(models.InventoryAsset).where(
        models.InventoryAsset.warehouse_id == int(warehouse_id),
        models.InventoryAsset.status == ASSET_IN_STOCK,
    )
    if getattr(scope, "scope_type", None) == "partial" and getattr(scope, "material_ids", None):
        stmt = stmt.where(models.InventoryAsset.material_id.in_(
            [int(x) for x in scope.material_ids]))
    return (await db.scalar(stmt) or 0) > 0


@router.post("/stocktakes/quick-start", response_model=schemas.StocktakeRead,
             dependencies=[Depends(_WRITE)])
async def quick_start_stocktake(
    payload: schemas.StocktakeCreate, db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """**原子发起盘点**（WP13-A / P1）：建单 + 冻结账面快照 + 置 counting 一次完成。

    所有校验都在第一次写（含编号分配/插入）之前完成；失败不留下草稿单、不消耗编号：
    仓库存在/启用/自有非虚拟 → 范围非空与库位归属 → 范围内确有 `qty != 0` 的余额。
    单事务，末尾唯一一次 `commit()`。旧 `POST /stocktakes` + `POST /{sid}/start`
    保留给草稿工作流，前端「发起盘点」改走本端点。
    """
    wh = await _get_warehouse(db, payload.warehouse_id, must_active=True)
    _assert_self_warehouse(wh, "盘点", allow_virtual=False)
    if payload.scope_type == "partial" and not payload.material_ids and not payload.location_ids:
        raise HTTPException(400, "按范围盘点时，至少选择一项物料或库位")
    if payload.location_ids:
        await _assert_location_scope(db, wh, [(wh.id, lid) for lid in payload.location_ids])

    stmt = select(models.StockBalance).where(
        models.StockBalance.warehouse_id == wh.id,
        models.StockBalance.qty != 0,
    )
    if payload.scope_type == "partial":
        if payload.material_ids:
            stmt = stmt.where(models.StockBalance.material_id.in_(
                [int(x) for x in payload.material_ids]))
        if payload.location_ids:
            stmt = stmt.where(models.StockBalance.location_id.in_(
                [int(x) for x in payload.location_ids]))
    bals = (await db.execute(stmt.order_by(models.StockBalance.material_id))).scalars().all()
    if not bals and not await _has_serial_assets(db, payload.warehouse_id, payload):
        # B5-24：一物一码库存真源是资产台账（无数量余额）—— 只有条码的仓也可发起盘点（走扫码）
        raise HTTPException(400, "该范围内没有库存，无需盘点")

    # —— 以下才开始写；编号分配行锁持有到唯一 commit ——
    order = models.WhStocktakeOrder(
        order_no=await allocate_no(db, "WS"),
        warehouse_id=payload.warehouse_id, status=STOCKTAKE_COUNTING,
        scope_type=payload.scope_type, total_items=len(bals), diff_items=0,
        created_by=user.id, counted_by=user.id, counted_at=_now(),
        remark=payload.remark,
    )
    db.add(order)
    await db.flush()
    for bal in bals:
        db.add(models.WhStocktakeItem(
            order_id=order.id, material_id=bal.material_id, location_id=bal.location_id,
            book_qty=_q4(bal.qty), book_amount=_q2(bal.amount), book_avg_cost=_q6(_avg_cost(bal)),
            diff_qty=_ZERO, diff_amount=_ZERO,
        ))
    await db.commit()
    await db.refresh(order)
    return await _stocktake_read(db, order)


@router.get("/stocktakes/{sid}", response_model=schemas.StocktakeRead, dependencies=[Depends(_READ)])
async def get_stocktake(sid: int, db: AsyncSession = Depends(get_db)):
    return await _stocktake_read(db, await _get_stocktake(db, sid))


@router.get("/stocktakes/{sid}/export", dependencies=[Depends(_READ)])
async def export_stocktake(sid: int, db: AsyncSession = Depends(get_db)):
    """盘点表导出 xlsx（明细 + 单头信息两张表）。"""
    order = await _get_stocktake(db, sid)
    data_model = await _stocktake_read(db, order)
    data = await run_in_threadpool(
        build_stocktake_xlsx, order, list(data_model.items or []), data_model.warehouse_name,
    )
    return xlsx_response(data, f"stocktake_{order.order_no}.xlsx")


@router.post("/stocktakes/{sid}/start", response_model=schemas.StocktakeRead, dependencies=[Depends(_WRITE)])
async def start_stocktake(
    sid: int,
    payload: Optional[schemas.StocktakeCreate] = None,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """启动盘点：**冻结账面快照**（此后出入库不影响本单差异口径）。

    范围以本次请求体为准（缺省沿用建单时的口径 = 全仓）；
    只冻结 qty != 0 的余额行 —— 零库存行的盘盈无法与"新入库"区分，属另一类业务（报溢单）。
    """
    order = await db.get(models.WhStocktakeOrder, sid, with_for_update=True)
    if order is None:
        raise HTTPException(404, "盘点单不存在")
    if order.status != STOCKTAKE_DRAFT:
        raise HTTPException(400, f"当前状态（{order.status}）不能启动")
    wh = await _get_warehouse(db, order.warehouse_id, must_active=True)

    scope_type = payload.scope_type if payload else order.scope_type
    material_ids = payload.material_ids if payload else None
    location_ids = payload.location_ids if payload else None
    if scope_type == "partial" and not material_ids and not location_ids:
        raise HTTPException(400, "按范围盘点时，至少选择一项物料或库位")
    if location_ids:
        await _assert_location_scope(db, wh, [(wh.id, lid) for lid in location_ids])

    stmt = select(models.StockBalance).where(
        models.StockBalance.warehouse_id == wh.id, models.StockBalance.qty != 0,
    )
    if scope_type == "partial":
        if material_ids:
            stmt = stmt.where(models.StockBalance.material_id.in_([int(x) for x in material_ids]))
        if location_ids:
            stmt = stmt.where(models.StockBalance.location_id.in_([int(x) for x in location_ids]))
    bals = (await db.execute(stmt.order_by(models.StockBalance.material_id))).scalars().all()
    if not bals and not await _has_serial_assets(db, wh.id, payload or order):
        raise HTTPException(400, "该范围内没有库存，无需盘点")

    for bal in bals:
        db.add(models.WhStocktakeItem(
            order_id=order.id, material_id=bal.material_id, location_id=bal.location_id,
            book_qty=_q4(bal.qty), book_amount=_q2(bal.amount), book_avg_cost=_q6(_avg_cost(bal)),
            diff_qty=_ZERO, diff_amount=_ZERO,
        ))
    order.scope_type = scope_type
    order.status = STOCKTAKE_COUNTING
    order.total_items = len(bals)
    order.diff_items = 0
    order.counted_by = user.id
    order.counted_at = _now()
    await db.commit()
    await db.refresh(order)
    return await _stocktake_read(db, order)


@router.post("/stocktakes/{sid}/count", response_model=schemas.StocktakeRead, dependencies=[Depends(_WRITE)])
async def count_stocktake(sid: int, payload: schemas.StocktakeCountIn, db: AsyncSession = Depends(get_db)):
    """录入初盘数。允许分多次提交（按行覆盖），全部录完再提交复盘。"""
    order = await db.get(models.WhStocktakeOrder, sid, with_for_update=True)
    if order is None:
        raise HTTPException(404, "盘点单不存在")
    if order.status not in (STOCKTAKE_COUNTING, STOCKTAKE_RECHECK):
        raise HTTPException(400, f"当前状态（{order.status}）不能录入初盘")
    items = {int(i.id): i for i in (await db.execute(
        select(models.WhStocktakeItem).where(models.WhStocktakeItem.order_id == sid)
    )).scalars().all()}
    for row in payload.rows:
        it = items.get(int(row.item_id))
        if it is None:
            raise HTTPException(400, f"盘点明细 id={row.item_id} 不属于本单")
        it.count_qty = _q4(_d(row.count_qty)) if row.count_qty is not None else None
        if row.diff_reason is not None:
            it.diff_reason = row.diff_reason
        final = it.count_qty if it.count_qty is not None else _ZERO
        it.diff_qty, it.diff_amount = _stocktake_diff(
            _d(it.book_qty), _d(it.book_amount), _d(it.book_avg_cost), _d(final)
        )
    order.diff_items = sum(1 for i in items.values() if _d(i.diff_qty) != 0)
    order.status = STOCKTAKE_RECHECK
    await db.commit()
    await db.refresh(order)
    return await _stocktake_read(db, order)


@router.post("/stocktakes/{sid}/recheck", response_model=schemas.StocktakeRead, dependencies=[Depends(_WRITE)])
async def recheck_stocktake(sid: int, payload: schemas.StocktakeRecheckIn, db: AsyncSession = Depends(get_db),
                            user: models.User = Depends(get_current_user)):
    """录入复盘数（只对差异行复盘即可；未提交的行沿用初盘数）。"""
    order = await db.get(models.WhStocktakeOrder, sid, with_for_update=True)
    if order is None:
        raise HTTPException(404, "盘点单不存在")
    if order.status != STOCKTAKE_RECHECK:
        raise HTTPException(400, f"当前状态（{order.status}）不能复盘")
    rows_db = (await db.execute(
        select(models.WhStocktakeItem).where(models.WhStocktakeItem.order_id == sid)
    )).scalars().all()
    items = {int(i.id): i for i in rows_db}
    for row in payload.rows:
        it = items.get(int(row.item_id))
        if it is None:
            raise HTTPException(400, f"盘点明细 id={row.item_id} 不属于本单")
        it.recheck_qty = _q4(_d(row.recheck_qty))
        if row.diff_reason is not None:
            it.diff_reason = row.diff_reason
        it.diff_qty, it.diff_amount = _stocktake_diff(
            _d(it.book_qty), _d(it.book_amount), _d(it.book_avg_cost), _d(it.recheck_qty)
        )
    order.diff_items = sum(1 for i in rows_db if _d(i.diff_qty) != 0)
    order.recheck_by = user.id
    order.recheck_at = _now()
    await db.commit()
    await db.refresh(order)
    return await _stocktake_read(db, order)


@router.post("/stocktakes/{sid}/post", response_model=schemas.StocktakeRead, dependencies=[Depends(_ADJUST)])
async def post_stocktake(sid: int, allow_unlisted: bool = Query(
        False, description="未录入复盘数的行按账面数处理；默认拒绝，需显式确认"),
    db: AsyncSession = Depends(get_db), user: models.User = Depends(get_current_user)):
    """审核调账（高风险，需 warehouse:adjust）。

    🔴 账实一致性校验：调账前逐行核对**当前余额 == 启动时的账面快照**。
    不等说明盘点期间发生过出入库（或已被别的单据改动），此时按 final_qty 覆盖会静默吞掉那些变动
    ⇒ 直接 409，要求重新启动盘点或先处理变动单据。这是刻意不做"自动兼容"的地方。
    """
    order = await db.get(models.WhStocktakeOrder, sid, with_for_update=True)
    if order is None:
        raise HTTPException(404, "盘点单不存在")
    if order.status not in (STOCKTAKE_COUNTING, STOCKTAKE_RECHECK):
        raise HTTPException(400, f"当前状态（{order.status}）不能审核调账")
    items = (await db.execute(
        select(models.WhStocktakeItem).where(models.WhStocktakeItem.order_id == sid)
    )).scalars().all()
    if not items:
        # 只有一物一码资产的盘点：明细走扫码记录（WhStocktakeAsset），无数量余额行可调
        n_scans = await db.scalar(
            select(func.count()).select_from(models.WhStocktakeAsset)
            .where(models.WhStocktakeAsset.order_id == sid)
        ) or 0
        if not n_scans:
            raise HTTPException(400, "盘点明细不能为空")

    # 未录入的行：默认拒绝（防漏盘），显式 allow_unlisted=true 时按账面数（无差异）处理。
    # ⚠️ 不能默认静默按账面数 —— 那会让"漏盘"看起来像"账实相符"。
    missing = [i for i in items if (i.recheck_qty is None and i.count_qty is None)]
    if missing and not allow_unlisted:
        raise HTTPException(
            400,
            f"还有 {len(missing)} 项未录入复盘数；请补录，或确认按账面数处理后重试（allow_unlisted=true）",
        )

    # 先做一致性预检（全部通过才动账），避免"改了一半再报错"
    # M3：预检阶段就按 key 排序预锁，避免与并发过账交叉死锁
    await _lock_balances_sorted(
        db, [(order.warehouse_id, int(it.material_id), it.location_id) for it in items]
    )
    for it in items:
        bal = await _lock_balance(db, order.warehouse_id, it.material_id, it.location_id)
        if _q4(bal.qty) != _q4(it.book_qty):
            m = await db.get(models.Material, it.material_id)
            raise HTTPException(
                409,
                f"物料「{m.name if m else it.material_id}」当前库存 {bal.qty} 与盘点账面 {it.book_qty} 不一致："
                f"盘点期间发生了出入库或另一张单据已过账。请重新启动盘点后再提交。",
            )

    wh = await db.get(models.Warehouse, int(order.warehouse_id))
    if wh is None:
        raise HTTPException(404, "盘点仓不存在")
    adjusted = 0
    for it in items:
        final = _q4(
            it.recheck_qty if it.recheck_qty is not None
            else (it.count_qty if it.count_qty is not None else it.book_qty)
        )
        it.final_qty = final
        diff_qty, diff_amount = _stocktake_diff(
            _d(it.book_qty), _d(it.book_amount), _d(it.book_avg_cost), final
        )
        it.diff_qty, it.diff_amount = diff_qty, diff_amount
        if diff_qty == 0 and diff_amount == 0:
            continue
        # 盘点调账 = 统一入库/出库动作（正差入库、负差出库；零数量只调金额）
        await stock_adjust(
            db, warehouse=wh, location_id=it.location_id, material_id=int(it.material_id),
            qty_delta=diff_qty, amount_delta=diff_amount, biz_type="stocktake_adjust",
            doc_type="stocktake", doc_id=order.id, doc_no=order.order_no, doc_item_id=it.id,
            user_id=user.id, unit_cost=_q6(it.book_avg_cost),
            remark=it.diff_reason or f"盘点单 {order.order_no} 调账",
        )
        adjusted += 1

    order.status = STOCKTAKE_POSTED
    order.posted_by = user.id
    order.posted_at = _now()
    order.diff_items = sum(1 for i in items if _d(i.diff_qty) != 0)
    await db.commit()
    await db.refresh(order)
    return await _stocktake_read(db, order)


@router.post("/stocktakes/{sid}/void", response_model=schemas.StocktakeRead, dependencies=[Depends(_WRITE)])
async def void_stocktake(sid: int, payload: Optional[dict] = None, db: AsyncSession = Depends(get_db)):
    order = await db.get(models.WhStocktakeOrder, sid, with_for_update=True)
    if order is None:
        raise HTTPException(404, "盘点单不存在")
    if order.status == STOCKTAKE_VOID:
        raise HTTPException(400, "该单已作废")
    if order.status == STOCKTAKE_POSTED:
        raise HTTPException(400, "已过账的盘点单不能作废；请新建盘点反向调整")
    order.status = STOCKTAKE_VOID
    order.voided_at = _now()
    order.void_reason = (payload or {}).get("reason")
    await db.commit()
    await db.refresh(order)
    return await _stocktake_read(db, order)


@router.delete("/stocktakes/{sid}", dependencies=[Depends(_WRITE)])
async def delete_stocktake(sid: int, db: AsyncSession = Depends(get_db)):
    order = await _get_stocktake(db, sid)
    if order.status != STOCKTAKE_DRAFT:
        raise HTTPException(400, "只有草稿状态的盘点单可以删除；已启动请作废")
    # B5-32：清理多态关联（adopt 可能建出 doc_type="stocktake" 的 wh_doc_assets 行）
    await db.execute(sa_delete(models.WhDocAsset).where(
        models.WhDocAsset.doc_type == "stocktake", models.WhDocAsset.doc_id == sid))
    await db.delete(order)
    await db.commit()
    return {"ok": True}


@router.post("/stocktakes/{oid}/scan", response_model=schemas.StocktakeScanRead,
             dependencies=[Depends(_WRITE)])
async def scan_stocktake_asset(
    oid: int, payload: schemas.StocktakeScanIn,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """扫码/人工录入一条现场记录（R-0291 P3）。

    幂等：同一个码重复扫只留一条（返回 `duplicated=True` 并带回首次结果）。
    未匹配（`matched=False`）**照样落库** —— 现场有、系统无的货必须能被记录，
    否则盘盈无处安放。
    """
    order = await db.get(models.WhStocktakeOrder, oid)
    if order is None:
        raise HTTPException(404, "盘点单不存在")
    if order.status not in (STOCKTAKE_DRAFT, STOCKTAKE_COUNTING):
        raise HTTPException(400, f"盘点单状态为 {order.status}，不能继续录入")
    code = (payload.code or "").strip().upper()
    if not code:
        raise HTTPException(400, "编码不能为空")

    asset = await db.scalar(
        select(models.InventoryAsset).where(models.InventoryAsset.asset_code == code)
    )
    exist = await db.scalar(
        select(models.WhStocktakeAsset).where(
            models.WhStocktakeAsset.order_id == oid,
            models.WhStocktakeAsset.scanned_code == code,
        )
    )
    if exist is not None:
        a2 = await db.get(models.InventoryAsset, exist.asset_id) if exist.asset_id else None
        m2 = await db.get(models.Material, a2.material_id) if a2 else None
        return schemas.StocktakeScanRead(
            id=int(exist.id), scanned_code=code, matched=a2 is not None,
            asset_id=int(a2.id) if a2 else None, asset_code=getattr(a2, "asset_code", None),
            material_name=m2.name if m2 else None,
            status=getattr(a2, "status", None),
            duplicated=True, message="该码已录入过（未重复记录）",
        )

    rec = models.WhStocktakeAsset(
        order_id=oid, asset_id=int(asset.id) if asset else None, scanned_code=code,
        scan_method=payload.method, scanned_location_id=payload.location_id,
        scanned_by=user.id, note=payload.note,
    )
    db.add(rec)
    await db.commit()
    await db.refresh(rec)
    m = await db.get(models.Material, asset.material_id) if asset else None
    wh = await db.get(models.Warehouse, asset.warehouse_id) if asset and asset.warehouse_id else None
    return schemas.StocktakeScanRead(
        id=int(rec.id), scanned_code=code, matched=asset is not None,
        asset_id=int(asset.id) if asset else None,
        asset_code=asset.asset_code if asset else None,
        material_name=m.name if m else None,
        status=asset.status if asset else None,
        warehouse_name=wh.name if wh else None,
        message=None if asset else "系统里没有这个码（记为「现场有、系统无」）",
    )


@router.get("/stocktakes/{oid}/scans", response_model=List[schemas.StocktakeScanRecordRead],
            dependencies=[Depends(_READ)])
async def list_stocktake_scans(oid: int, db: AsyncSession = Depends(get_db)):
    """本次盘点已录入的现场记录（扫码/人工），工作台左栏展示。"""
    rows = (await db.execute(
        select(models.WhStocktakeAsset, models.InventoryAsset.asset_code, models.Material.name)
        .outerjoin(models.InventoryAsset,
                   models.InventoryAsset.id == models.WhStocktakeAsset.asset_id)
        .outerjoin(models.Material, models.Material.id == models.InventoryAsset.material_id)
        .where(models.WhStocktakeAsset.order_id == oid)
        .order_by(models.WhStocktakeAsset.id)
    )).all()
    out = []
    for rec, acode, mname in rows:
        item = schemas.StocktakeScanRecordRead.model_validate(rec)
        item.asset_code = acode
        item.material_name = mname
        out.append(item)
    return out


@router.get("/stocktakes/{oid}/issues", response_model=List[schemas.StocktakeIssueRead],
            dependencies=[Depends(_READ)])
async def stocktake_issues(oid: int, db: AsyncSession = Depends(get_db)):
    """盘点问题清单（R-0291 P3）：五分类 + 两异常。

    - `location`  位置不符（库位）
    - `warehouse` 位置不符（仓库）→ 自有仓调拨 / 客户仓退回
    - `status`    状态不符（在途/已交付/待检/报废，现场却有）
    - `missing`   系统有、现场无
    - `unknown`   现场有、系统无
    - `duplicate` 一物多码
    按库位排序（现场按货架走）。
    """
    order = await db.get(models.WhStocktakeOrder, oid)
    if order is None:
        raise HTTPException(404, "盘点单不存在")
    scans = (await db.execute(
        select(models.WhStocktakeAsset).where(models.WhStocktakeAsset.order_id == oid)
    )).scalars().all()

    rows = (await db.execute(
        select(models.InventoryAsset, models.Material.name, models.WarehouseLocation.code)
        .join(models.Material, models.Material.id == models.InventoryAsset.material_id)
        .outerjoin(models.WarehouseLocation,
                   models.WarehouseLocation.id == models.InventoryAsset.location_id)
        .where(models.InventoryAsset.warehouse_id == order.warehouse_id)
    )).all()
    if order.scope_type == "partial":
        items = (await db.execute(
            select(models.WhStocktakeItem).where(models.WhStocktakeItem.order_id == oid)
        )).scalars().all()
        mats = {int(i.material_id) for i in items}
        locs = {int(i.location_id) for i in items if i.location_id}
        rows = [
            r for r in rows
            if int(r[0].material_id) in mats
            and (not locs or int(r[0].location_id or 0) in locs)
        ]
    by_id = {int(a.id): (a, mname, loc) for a, mname, loc in rows}
    scanned_ids = {int(s.asset_id) for s in scans if s.asset_id}

    issues: list[schemas.StocktakeIssueRead] = []
    codes_of_asset: dict[int, list[str]] = {}
    for s in scans:
        if s.asset_id is None:
            issues.append(schemas.StocktakeIssueRead(
                kind="unknown", code=s.scanned_code,
                detail="现场有、系统无：这个码在系统里不存在",
                suggested="查清来源后建码补入库；不是我们的货则忽略",
                resolved=bool(s.resolved_action),
            ))
            continue
        aid = int(s.asset_id)
        codes_of_asset.setdefault(aid, []).append(s.scanned_code)
        hit = by_id.get(aid)
        if hit is None:
            a = await db.get(models.InventoryAsset, aid)
            m = await db.get(models.Material, a.material_id) if a else None
            wh = await db.get(models.Warehouse, a.warehouse_id) if a and a.warehouse_id else None
            issues.append(schemas.StocktakeIssueRead(
                kind="warehouse", code=s.scanned_code, asset_id=aid,
                asset_code=getattr(a, "asset_code", None), material_name=m.name if m else None,
                location_name=wh.name if wh else None,
                detail=f"系统记在「{wh.name if wh else '未知仓'}」，现场在本仓",
                suggested="自有仓之间走调拨；客户仓走「客户退回」",
                resolved=bool(s.resolved_action),
            ))
            continue
        a, mname, loc = hit
        if a.status != ASSET_IN_STOCK:
            issues.append(schemas.StocktakeIssueRead(
                kind="status", code=s.scanned_code, asset_id=aid, asset_code=a.asset_code,
                material_name=mname, location_name=loc,
                detail=f"系统状态为「{a.status}」，现场却有实物",
                suggested="按状态补流程：在途→接收；已交付→客户退回；待检→检验放行；报废→恢复",
                resolved=bool(s.resolved_action),
            ))
        elif s.scanned_location_id and a.location_id and int(s.scanned_location_id) != int(a.location_id):
            issues.append(schemas.StocktakeIssueRead(
                kind="location", code=s.scanned_code, asset_id=aid, asset_code=a.asset_code,
                material_name=mname, location_name=loc,
                detail=f"系统在库位「{loc or '无'}」，扫描时在另一个库位",
                suggested="挪库位（同仓内调整）",
                resolved=bool(s.resolved_action),
            ))

    for aid, codes in codes_of_asset.items():
        if len(codes) > 1:
            # ⚠️ 扫描码可能来自非本仓资产 ⇒ `by_id` 未收录时三字段均取 None。
            #   这里用**新变量名**（*_dup）而不是复用上面的 `a, mname, loc`：后者已被推断为
            #   非空 str，再赋 None 会触发 mypy `assignment` 门禁；行为与旧代码一致。
            hit_dup = by_id.get(aid)
            a_dup = hit_dup[0] if hit_dup is not None else None
            mname_dup = hit_dup[1] if hit_dup is not None else None
            loc_dup = hit_dup[2] if hit_dup is not None else None
            issues.append(schemas.StocktakeIssueRead(
                kind="duplicate", code="、".join(codes), asset_id=aid,
                asset_code=getattr(a_dup, "asset_code", None), material_name=mname_dup, location_name=loc_dup,
                detail=f"一物多码：同一件资产对应 {len(codes)} 个码",
                suggested="确认后作废多余标签（旧码），系统只保留一个",
            ))

    for aid, (a, mname, loc) in by_id.items():
        if a.status == ASSET_IN_STOCK and aid not in scanned_ids:
            issues.append(schemas.StocktakeIssueRead(
                kind="missing", asset_id=aid, asset_code=a.asset_code,
                material_name=mname, location_name=loc,
                detail="系统有、现场无（本次未扫到）",
                suggested="核对该设备最后出现的流程；确认丢失则置「盘亏」",
            ))

    issues.sort(key=lambda x: (x.location_name or "~", x.kind, x.asset_code or x.code or ""))
    return issues
