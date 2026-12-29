"""仓库 · 档案与库位（R-0336 4B：从 warehouse.py 按域拆出）。"""
from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from ..database import get_db
from ..deps import get_current_user
from ..helpers import paginate
from ..money import _d
from ..numbering_alloc import allocate_no
from ..permissions import ADMIN_CODE, has_permission, require_any
from ..commissioning_perm import ACCESS_READ, build_project_acl_from_db
from .warehouse import (
    _CONFIG, _LIKE_ESCAPE, _READ, _READ_ANY, _assert_not_last_party_warehouse,
    _get_location, _get_warehouse, _name_map, escape_like,
)

router = APIRouter()


# ============================== 仓库档案 ==============================
@router.get("/options", response_model=List[schemas.WarehouseOptionRead],
            dependencies=[Depends(_READ_ANY)],
            summary="仓库下拉候选（合同页下单/到货用；只回非敏感档案字段）")
async def list_warehouse_options(
    active: Optional[bool] = Query(
        None, description="None=全部（默认；前端要能区分“没有仓”与“有仓但已停用”）"),
    limit: int = Query(1000, ge=1, le=2000),
    db: AsyncSession = Depends(get_db),
):
    """给**非仓库模块**的写路径（采购下单/到货、供货下单/到货、移交）提供仓库候选。

    - 闸门 = ``warehouse:read`` **或** ``supply:read`` **或** ``purchase:read``；
    - 只回 id / 编码 / 名称 / 类型 / 所有者 / 默认 / 虚拟 / 启用态 / 排序，
      **不含地址、负责人、备注，也不含任何库存合计**；
    - 默认含停用行：前端据此给出「已停用，请启用」而不是误报「还没有仓库」。
    """
    stmt = select(models.Warehouse).order_by(models.Warehouse.sort_order, models.Warehouse.id)
    if active is not None:
        stmt = stmt.where(models.Warehouse.is_active.is_(active))
    rows = (await db.execute(stmt.limit(limit))).scalars().all()
    cmap = await _name_map(db, models.Customer, (w.owner_customer_id for w in rows), attr="name")
    smap = await _name_map(db, models.Supplier, (w.owner_supplier_id for w in rows), attr="name")
    out = []
    for w in rows:
        item = schemas.WarehouseOptionRead.model_validate(w)
        item.owner_label = _owner_label(w, cmap, smap)
        out.append(item)
    return out


@router.get("/options/project-nodes", response_model=List[schemas.ProjectNodeOptionRead],
            dependencies=[Depends(require_any("warehouse:write", "warehouse:post"))])
async def list_project_node_options(
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """项目领用节点最小候选（WP5 / H3；纯仓库岗不依赖 commissioning:read）。

    闸门 = `warehouse:write` 或 `warehouse:post`（建单/过账所需）；只回 active 节点，
    按 `sort_order, id` 排序；应用项目节点 ACL（`build_project_acl_from_db`，
    未配置授权树默认开放；admin 直通）。返回字段仅 id/name/code/level/contract_id。
    """
    all_nodes = (await db.execute(
        select(models.ProjectNode).order_by(models.ProjectNode.sort_order, models.ProjectNode.id)
    )).scalars().all()
    by_id = {int(n.id): n for n in all_nodes}

    def _level(n) -> int:
        lv, cur, seen = 1, n, set()
        while cur is not None and cur.parent_id is not None:
            if cur.id in seen:
                break
            seen.add(cur.id)
            par = by_id.get(int(cur.parent_id))
            if par is None:
                break
            lv += 1
            cur = par
        return lv

    is_admin = has_permission(user, ADMIN_CODE)
    ctx = None if is_admin else await build_project_acl_from_db(db)
    out = []
    for n in all_nodes:
        if not n.is_active:
            continue
        if ctx is not None and not ctx.node_allowed(user.id, int(n.id), ACCESS_READ):
            continue
        out.append(schemas.ProjectNodeOptionRead(
            id=int(n.id), name=n.name, code=n.code, level=_level(n),
            contract_id=int(n.contract_id) if n.contract_id else None,
        ))
    return out


@router.get("/warehouses", response_model=List[schemas.WarehouseRead], dependencies=[Depends(_READ)])
async def list_warehouses(
    response: Response,
    q: Optional[str] = Query(None),
    active: Optional[bool] = Query(None),
    owner_type: Optional[str] = Query(None, description="self/customer/supplier"),
    virtual: Optional[bool] = Query(None, description="只看虚拟仓 / 只看实体仓"),
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
):
    stmt = select(models.Warehouse).order_by(models.Warehouse.sort_order, models.Warehouse.id)
    if q:
        kw = f"%{escape_like(q.strip())}%"
        stmt = stmt.where(or_(models.Warehouse.name.ilike(kw, escape=_LIKE_ESCAPE), models.Warehouse.code.ilike(kw, escape=_LIKE_ESCAPE)))
    if active is not None:
        stmt = stmt.where(models.Warehouse.is_active.is_(active))
    if owner_type:
        stmt = stmt.where(models.Warehouse.owner_type == owner_type)
    if virtual is not None:
        stmt = stmt.where(models.Warehouse.is_virtual.is_(virtual))
    rows = await paginate(db, stmt, response=response, limit=limit, offset=offset, capacity_name="warehouses")

    # 聚合：SKU 数 / 总量 / 总金额（一次 group by，避免逐仓查询）
    agg = {
        int(wid): (int(cnt), float(_d(q)), float(_d(a)))
        for wid, cnt, q, a in (await db.execute(
            select(
                models.StockBalance.warehouse_id,
                func.count(),
                func.coalesce(func.sum(models.StockBalance.qty), 0),
                func.coalesce(func.sum(models.StockBalance.amount), 0),
            )
            .where(models.StockBalance.qty != 0)
            .group_by(models.StockBalance.warehouse_id)
        )).all()
    }
    mgr = await _name_map(db, models.User, (w.manager_user_id for w in rows), attr="full_name")
    cmap = await _name_map(db, models.Customer, (w.owner_customer_id for w in rows), attr="name")
    smap = await _name_map(db, models.Supplier, (w.owner_supplier_id for w in rows), attr="name")
    out = []
    for w in rows:
        cnt, qv, av = agg.get(int(w.id), (0, 0.0, 0.0))
        item = schemas.WarehouseRead.model_validate(w)
        item.manager_name = mgr.get(int(w.manager_user_id)) if w.manager_user_id else None
        item.owner_label = _owner_label(w, cmap, smap)
        item.sku_count, item.total_qty, item.total_amount = cnt, qv, av
        out.append(item)
    return out


async def _owner_name_maps(db: AsyncSession, wh) -> tuple[dict, dict]:
    """仓库所有者的名称映射（派生，不落库）。

    ⚠️ R-0320（mypy 查出的**真隐患**）：客户/供应商档案被硬删后，
    `wh.owner_customer_id` 仍是非空（FK 是 SET NULL，但历史数据未必干净），
    `db.get()` 会返回 None —— 原来是直接 `.name`，等于**任何一次仓库列表请求都可能 500**。
    现在取不到就不放进 map，由 `_owner_label` 兜底显示 `#id`。
    """
    cmap: dict = {}
    if wh.owner_customer_id:
        c = await db.get(models.Customer, wh.owner_customer_id)
        if c is not None:
            cmap[int(wh.owner_customer_id)] = c.name
    smap: dict = {}
    if wh.owner_supplier_id:
        sp = await db.get(models.Supplier, wh.owner_supplier_id)
        if sp is not None:
            smap[int(wh.owner_supplier_id)] = sp.name
    return cmap, smap


def _owner_label(w, cmap: dict, smap: dict) -> str:
    """所有者显示名（派生，不落库）。"""
    if w.owner_type == "customer":
        return "客户：" + (cmap.get(int(w.owner_customer_id)) or f"#{w.owner_customer_id}")
    if w.owner_type == "supplier":
        return "供应商：" + (smap.get(int(w.owner_supplier_id)) or f"#{w.owner_supplier_id}")
    if w.owner_type == "other":
        return "其他：" + (w.owner_name or "")
    return "自有"


async def _validate_owner(db: AsyncSession, data: dict) -> None:
    """校验「所有者类型 × 标识列」。

    DB 有 `ck_warehouses_owner` 兜底，但违反时是 500 + 英文约束名，对使用者无意义；
    这里给中文原因。**非自有必须有所有者**：货在谁的地方必须能答出来。
    """
    ot = data.get("owner_type") or "self"
    cid = data.get("owner_customer_id")
    sid = data.get("owner_supplier_id")
    nm = (data.get("owner_name") or "").strip()
    if ot == "self":
        if cid or sid or nm:
            raise HTTPException(400, "自有仓库不能绑定所有者；如属他人仓库，请把所有者类型改为客户/供应商/其他")
    elif ot == "customer":
        if not cid:
            raise HTTPException(400, "客户仓必须选择所属客户")
        if await db.get(models.Customer, cid) is None:
            raise HTTPException(404, "客户不存在")
    elif ot == "supplier":
        if not sid:
            raise HTTPException(400, "供应商仓必须选择所属供应商")
        if await db.get(models.Supplier, sid) is None:
            raise HTTPException(404, "供应商不存在")
    elif ot == "other":
        # v4 §1.1：所有者只用 self/customer/supplier；存量 other 只读，不再新建
        raise HTTPException(
            400,
            "v4 起不再新建「其他」所有者仓库：请选择客户仓 / 供应商仓，"
            "自有仓请选「自有」",
        )
    else:
        raise HTTPException(400, "所有者类型不合法")
    if data.get("is_virtual") and ot == "self":
        raise HTTPException(400, "只有客户仓 / 供应商仓可以是虚拟仓")


async def _clear_other_defaults(db: AsyncSession, wh: models.Warehouse) -> None:
    """把同一所有者的其它默认仓清掉（DB 三条部分唯一索引只覆盖 self/customer/supplier）。"""
    stmt = (
        models.Warehouse.__table__.update()  # type: ignore[attr-defined]  # __table__ 标注是 FromClause，实际是 Table（有 .update()）
        .where(models.Warehouse.id != wh.id, models.Warehouse.is_default.is_(True))
        .where(models.Warehouse.owner_type == wh.owner_type)
        .values(is_default=False)
    )
    if wh.owner_type == "customer":
        stmt = stmt.where(models.Warehouse.owner_customer_id == wh.owner_customer_id)
    elif wh.owner_type == "supplier":
        stmt = stmt.where(models.Warehouse.owner_supplier_id == wh.owner_supplier_id)
    elif wh.owner_type == "other":
        stmt = stmt.where(models.Warehouse.owner_name == wh.owner_name)
    await db.execute(stmt)


@router.post("/warehouses", response_model=schemas.WarehouseRead, dependencies=[Depends(_CONFIG)])
async def create_warehouse(payload: schemas.WarehouseCreate, db: AsyncSession = Depends(get_db),
                           user: models.User = Depends(get_current_user)):
    if payload.manager_user_id:
        if await db.get(models.User, payload.manager_user_id) is None:
            raise HTTPException(404, "负责人不存在")
    data = payload.model_dump()
    await _validate_owner(db, data)
    wh = models.Warehouse(code=await allocate_no(db, "WAREHOUSE"), created_by=user.id, **data)
    db.add(wh)
    await db.flush()
    if wh.is_default:
        await _clear_other_defaults(db, wh)
    await db.commit()
    await db.refresh(wh)
    item = schemas.WarehouseRead.model_validate(wh)
    cmap, smap = await _owner_name_maps(db, wh)
    item.owner_label = _owner_label(wh, cmap, smap)
    return item


@router.get("/warehouses/{wid}", response_model=schemas.WarehouseRead, dependencies=[Depends(_READ)])
async def get_warehouse(wid: int, db: AsyncSession = Depends(get_db)):
    wh = await _get_warehouse(db, wid)
    item = schemas.WarehouseRead.model_validate(wh)
    if wh.manager_user_id:
        u = await db.get(models.User, wh.manager_user_id)
        item.manager_name = u.full_name if u else None
    cmap, smap = await _owner_name_maps(db, wh)
    item.owner_label = _owner_label(wh, cmap, smap)
    sku, qv, av = (await db.execute(
        select(func.count(), func.coalesce(func.sum(models.StockBalance.qty), 0),
               func.coalesce(func.sum(models.StockBalance.amount), 0))
        .where(models.StockBalance.warehouse_id == wid, models.StockBalance.qty != 0)
    )).one()
    item.sku_count, item.total_qty, item.total_amount = int(sku), float(_d(qv)), float(_d(av))
    return item


@router.patch("/warehouses/{wid}", response_model=schemas.WarehouseRead, dependencies=[Depends(_CONFIG)])
async def update_warehouse(wid: int, payload: schemas.WarehouseUpdate, db: AsyncSession = Depends(get_db)):
    wh = await _get_warehouse(db, wid)
    data = payload.model_dump(exclude_unset=True)
    if data.get("manager_user_id") and await db.get(models.User, data["manager_user_id"]) is None:
        raise HTTPException(404, "负责人不存在")
    # 库位开关只在「该仓没有任何库位账」时允许改动，避免既有库位账变孤儿
    if "location_enabled" in data and bool(data["location_enabled"]) != bool(wh.location_enabled):
        used = await db.scalar(
            select(func.count()).select_from(models.StockBalance)
            .where(models.StockBalance.warehouse_id == wid, models.StockBalance.location_id.is_not(None),
                   models.StockBalance.qty != 0)
        )
        if used:
            raise HTTPException(400, "该仓库已有库位库存，不能切换库位管理开关")
        moves = await db.scalar(
            select(func.count()).select_from(models.StockMove)
            .where(models.StockMove.warehouse_id == wid, models.StockMove.location_id.is_not(None))
        )
        if moves:
            raise HTTPException(400, "该仓库已有库位流水，不能切换库位管理开关")
    # 所有者字段一旦给了就整体校验（前端可能只改 owner_type，此时其余列沿用旧值）
    merged = {k: getattr(wh, k) for k in (
        "owner_type", "owner_customer_id", "owner_supplier_id", "owner_name", "is_virtual",
    )}
    merged.update({k: v for k, v in data.items() if k in merged})
    # 「改类型」时把不再适用的标识列清空，否则会撞 ck_warehouses_owner。
    # ⚠️ 必须在 `_validate_owner` **之前**归一化：否则「客户仓 → 自有」这类改型会带着
    #    旧的 owner_customer_id 进入校验，被"自有仓库不能绑定所有者"直接 400
    #    （2026-11-28 实测：改型功能此前对任何带所有者的仓都不可用）。
    if merged["owner_type"] == "self":
        merged.update(owner_customer_id=None, owner_supplier_id=None, owner_name=None)
    elif merged["owner_type"] == "customer":
        merged.update(owner_supplier_id=None, owner_name=None)
    elif merged["owner_type"] == "supplier":
        merged.update(owner_customer_id=None, owner_name=None)
    else:
        merged.update(owner_customer_id=None, owner_supplier_id=None)
    await _validate_owner(db, merged)
    # B5-27：所有者三元组变化必须有守卫 —— 有业务数据（余额/流水/资产/单据）的仓不允许改归属；
    #   改走后还要保证原所有者名下仍有仓（不得把往来单位的唯一仓「改」成别人的）。
    orig_owner = (wh.owner_type, wh.owner_customer_id, wh.owner_supplier_id, wh.owner_name)
    new_owner = (merged["owner_type"], merged["owner_customer_id"], merged["owner_supplier_id"], merged["owner_name"])
    if new_owner != orig_owner:
        owner_refs = [
            (models.StockBalance, models.StockBalance.warehouse_id == wid, "库存"),
            (models.StockMove, models.StockMove.warehouse_id == wid, "库存流水"),
            (models.InventoryAsset, models.InventoryAsset.warehouse_id == wid, "一物一码资产"),
            (models.WhInboundOrder, models.WhInboundOrder.warehouse_id == wid, "入库单"),
            (models.WhOutboundOrder, models.WhOutboundOrder.warehouse_id == wid, "出库单"),
            (models.WhTransferOrder, or_(models.WhTransferOrder.from_warehouse_id == wid,
                                         models.WhTransferOrder.to_warehouse_id == wid), "调拨单"),
            (models.WhStocktakeOrder, models.WhStocktakeOrder.warehouse_id == wid, "盘点单"),
            (models.SupplyShipment, or_(models.SupplyShipment.from_warehouse_id == wid,
                                        models.SupplyShipment.to_warehouse_id == wid), "供货单"),
            (models.TransferRecord, or_(models.TransferRecord.from_warehouse_id == wid,
                                        models.TransferRecord.to_warehouse_id == wid), "移交记录"),
            (models.PurchaseArrival, or_(models.PurchaseArrival.warehouse_id == wid,
                                         models.PurchaseArrival.from_warehouse_id == wid), "采购到货"),
            (models.PurchaseSignoff, models.PurchaseSignoff.warehouse_id == wid, "采购签收"),
            (models.PurchaseOrder, or_(models.PurchaseOrder.deliver_to_warehouse_id == wid,
                                       models.PurchaseOrder.from_warehouse_id == wid), "采购下单"),
            (models.StockReservation, models.StockReservation.warehouse_id == wid, "库存预留"),
            (models.StockPendingLog, models.StockPendingLog.warehouse_id == wid, "待检量台账"),
            (models.SupplyShipmentStockSource, models.SupplyShipmentStockSource.warehouse_id == wid, "源仓分配"),
            (models.AssemblyOrder, models.AssemblyOrder.warehouse_id == wid, "组装单"),
        ]
        for model, cond, label in owner_refs:
            cnt = await db.scalar(select(func.count()).select_from(model).where(cond)) or 0
            if cnt:
                raise HTTPException(400, f"该仓库已有{label}记录，不能变更所有者类型/归属；请新建仓库")
        await _assert_not_last_party_warehouse(
            db,
            owner_type=orig_owner[0],
            owner_id=(orig_owner[1] if orig_owner[0] == "customer"
                      else orig_owner[2] if orig_owner[0] == "supplier" else None),
            wh_name=wh.name,
            action="变更所有者",
        )
    data.update({k: merged[k] for k in merged})
    # 停用最后一座往来单位仓 = 让该客户的合同在后续步骤突然无解 ⇒ 前移到档案动作拦截
    if data.get("is_active") is False and wh.is_active:
        await _assert_not_last_party_warehouse(
            db,
            owner_type=merged["owner_type"],
            owner_id=(merged["owner_customer_id"] if merged["owner_type"] == "customer"
                      else merged["owner_supplier_id"]),
            wh_name=wh.name,
            action="停用",
        )
    for k, v in data.items():
        setattr(wh, k, v)
    if data.get("is_default"):
        await _clear_other_defaults(db, wh)
    await db.commit()
    await db.refresh(wh)
    item = schemas.WarehouseRead.model_validate(wh)
    cmap, smap = await _owner_name_maps(db, wh)
    item.owner_label = _owner_label(wh, cmap, smap)
    return item


@router.delete("/warehouses/{wid}", dependencies=[Depends(_CONFIG)])
async def delete_warehouse(wid: int, db: AsyncSession = Depends(get_db)):
    """物理删只允许「零引用」：有库存/任何单据/库位/流水 → 400 提示改用停用。"""
    wh = await _get_warehouse(db, wid)
    # 先拦「往来单位唯一的仓」—— 它即使零引用也不能删（删了对方就再无仓可用）
    await _assert_not_last_party_warehouse(
        db,
        owner_type=wh.owner_type,
        owner_id=(wh.owner_customer_id if wh.owner_type == "customer" else wh.owner_supplier_id),
        wh_name=wh.name,
        action="删除",
    )
    for model, cond, label in (
        (models.StockBalance, models.StockBalance.warehouse_id == wid, "库存"),
        (models.StockMove, models.StockMove.warehouse_id == wid, "库存流水"),
        (models.WhInboundOrder, models.WhInboundOrder.warehouse_id == wid, "入库单"),
        (models.WhOutboundOrder, models.WhOutboundOrder.warehouse_id == wid, "出库单"),
        (models.WhTransferOrder,
         or_(models.WhTransferOrder.from_warehouse_id == wid, models.WhTransferOrder.to_warehouse_id == wid),
         "调拨单"),
        (models.WhStocktakeOrder, models.WhStocktakeOrder.warehouse_id == wid, "盘点单"),
        (models.WarehouseLocation, models.WarehouseLocation.warehouse_id == wid, "库位"),
        # B5-30：补齐所有指向 warehouses.id 的外键引用（否则撞 FK → 500）
        (models.InventoryAsset, models.InventoryAsset.warehouse_id == wid, "一物一码资产"),
        (models.StockReservation, models.StockReservation.warehouse_id == wid, "库存预留"),
        (models.StockPendingLog, models.StockPendingLog.warehouse_id == wid, "待检量台账"),
        (models.AssemblyOrder, models.AssemblyOrder.warehouse_id == wid, "组装单"),
        (models.SupplyShipment, or_(models.SupplyShipment.from_warehouse_id == wid,
                                    models.SupplyShipment.to_warehouse_id == wid), "供货单"),
        (models.TransferRecord, or_(models.TransferRecord.from_warehouse_id == wid,
                                    models.TransferRecord.to_warehouse_id == wid), "移交记录"),
        (models.PurchaseArrival, or_(models.PurchaseArrival.warehouse_id == wid,
                                     models.PurchaseArrival.from_warehouse_id == wid), "采购到货"),
        (models.PurchaseSignoff, models.PurchaseSignoff.warehouse_id == wid, "采购签收"),
        (models.PurchaseOrder, or_(models.PurchaseOrder.deliver_to_warehouse_id == wid,
                                   models.PurchaseOrder.from_warehouse_id == wid), "采购下单"),
    ):
        cnt = await db.scalar(select(func.count()).select_from(model).where(cond)) or 0
        if cnt:
            raise HTTPException(400, f"该仓库已有{label}记录，不能删除；请改为停用")
    try:
        await db.delete(wh)
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(400, "该仓库仍被其他业务数据引用，不能删除；请改为停用")
    return {"ok": True}


# ============================== 库位 ==============================
@router.get("/locations", response_model=List[schemas.LocationRead], dependencies=[Depends(_READ)])
async def list_locations(
    response: Response,
    warehouse_id: int = Query(...),
    active: Optional[bool] = Query(None),
    limit: int = Query(500, ge=1, le=2000),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
):
    stmt = (
        select(models.WarehouseLocation)
        .where(models.WarehouseLocation.warehouse_id == warehouse_id)
        .order_by(models.WarehouseLocation.sort_order, models.WarehouseLocation.id)
    )
    if active is not None:
        stmt = stmt.where(models.WarehouseLocation.is_active.is_(active))
    rows = await paginate(db, stmt, response=response, limit=limit, offset=offset)
    qmap = {
        int(lid): float(_d(q)) for lid, q in (await db.execute(
            select(models.StockBalance.location_id, func.coalesce(func.sum(models.StockBalance.qty), 0))
            .where(models.StockBalance.warehouse_id == warehouse_id,
                   models.StockBalance.location_id.is_not(None))
            .group_by(models.StockBalance.location_id)
        )).all() if lid is not None  # SQL 已过滤 NULL；此处再收窄类型供 mypy 门禁
    }
    out = []
    for loc in rows:
        item = schemas.LocationRead.model_validate(loc)
        item.qty = qmap.get(int(loc.id), 0.0)
        out.append(item)
    return out


@router.post("/locations", response_model=schemas.LocationRead, dependencies=[Depends(_CONFIG)])
async def create_location(payload: schemas.LocationCreate, db: AsyncSession = Depends(get_db)):
    wh = await _get_warehouse(db, payload.warehouse_id)
    if not wh.location_enabled:
        raise HTTPException(400, "该仓库未启用库位管理，请先在仓库设置中开启")
    dup = await db.scalar(select(models.WarehouseLocation).where(
        models.WarehouseLocation.warehouse_id == payload.warehouse_id,
        models.WarehouseLocation.code == payload.code,
    ))
    if dup:
        raise HTTPException(400, f"库位编码「{payload.code}」在该仓库已存在")
    loc = models.WarehouseLocation(**payload.model_dump())
    db.add(loc)
    await db.commit()
    await db.refresh(loc)
    item = schemas.LocationRead.model_validate(loc)
    item.warehouse_name = wh.name
    return item


@router.patch("/locations/{lid}", response_model=schemas.LocationRead, dependencies=[Depends(_CONFIG)])
async def update_location(lid: int, payload: schemas.LocationUpdate, db: AsyncSession = Depends(get_db)):
    loc = await _get_location(db, lid)
    data = payload.model_dump(exclude_unset=True)
    new_code = data.get("code")
    if new_code and new_code != loc.code:
        dup = await db.scalar(select(models.WarehouseLocation).where(
            models.WarehouseLocation.warehouse_id == loc.warehouse_id,
            models.WarehouseLocation.code == new_code,
            models.WarehouseLocation.id != lid,
        ))
        if dup:
            raise HTTPException(400, f"库位编码「{new_code}」在该仓库已存在")
    for k, v in data.items():
        setattr(loc, k, v)
    await db.commit()
    await db.refresh(loc)
    return schemas.LocationRead.model_validate(loc)


@router.delete("/locations/{lid}", dependencies=[Depends(_CONFIG)])
async def delete_location(lid: int, db: AsyncSession = Depends(get_db)):
    loc = await _get_location(db, lid)
    qty = await db.scalar(select(func.coalesce(func.sum(models.StockBalance.qty), 0)).where(
        models.StockBalance.location_id == lid
    ))
    if _d(qty) != 0:
        raise HTTPException(400, "该库位仍有库存，不能删除；请先移库或停用")
    moves = await db.scalar(select(func.count()).select_from(models.StockMove).where(
        models.StockMove.location_id == lid
    )) or 0
    if moves:
        raise HTTPException(400, "该库位已有库存流水，不能删除；请改为停用")
    # B5-30：库位被单据明细/资产引用同样不能删（FK RESTRICT → 否则 500）
    loc_refs = [
        (models.WhInboundItem, models.WhInboundItem.location_id == lid, "入库单明细"),
        (models.WhOutboundItem, models.WhOutboundItem.location_id == lid, "出库单明细"),
        (models.WhTransferItem, or_(models.WhTransferItem.from_location_id == lid,
                                    models.WhTransferItem.to_location_id == lid), "调拨单明细"),
        (models.WhStocktakeItem, models.WhStocktakeItem.location_id == lid, "盘点单明细"),
        (models.InventoryAsset, models.InventoryAsset.location_id == lid, "一物一码资产"),
    ]
    for model, cond, label in loc_refs:
        cnt = await db.scalar(select(func.count()).select_from(model).where(cond)) or 0
        if cnt:
            raise HTTPException(400, f"该库位已有{label}引用，不能删除；请改为停用")
    try:
        await db.delete(loc)
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(400, "该库位仍被其他业务数据引用，不能删除；请改为停用")
    return {"ok": True}


