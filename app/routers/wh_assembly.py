"""仓库 · 组装单（R-0336 4B：从 warehouse.py 按域拆出）。"""
from __future__ import annotations

from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from ..database import get_db
from ..warehouse_movement import apply_in as _apply_in, set_balance as _set_balance
from decimal import Decimal
from ..constants import ASSET_IN_STOCK, ASSET_MISSING
from .. import assembly_service, asset_service
from ..deps import get_current_user
from .warehouse import (
    _POST, _READ, _WRITE, _ZERO,
    _ensure_balance_rows, _lock_balance, _now, _q4,
    _write_move,
)

router = APIRouter()


@router.post("/stocktakes/{oid}/issues/resolve", dependencies=[Depends(_WRITE)])
async def resolve_stocktake_issue(
    oid: int, payload: schemas.StocktakeResolveIn,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """逐条处理盘点问题（R-0291 P3）。

    可执行动作随问题类型不同，服务端按实际数据校验，不信任前端传的 kind：
    - `missing`        确认丢失 → 资产置 `missing`
    - `move_location`  挪库位 → 改资产 `location_id`（同库内）
    - `adopt`          现场有系统无 → 按物料**重新生成新码**并补一笔入库
    - `ignore`         忽略并留痕
    - `handle_elsewhere` 转去别的单据（调拨/退回/补流程），这里只标记
    """
    order = await db.get(models.WhStocktakeOrder, oid)
    if order is None:
        raise HTTPException(404, "盘点单不存在")
    code = (payload.code or "").strip().upper()
    scan = await db.scalar(
        select(models.WhStocktakeAsset).where(
            models.WhStocktakeAsset.order_id == oid,
            models.WhStocktakeAsset.scanned_code == code,
        )
    )
    asset = await db.scalar(
        select(models.InventoryAsset).where(models.InventoryAsset.asset_code == code)
    )
    if scan is not None and scan.asset_id:
        asset = await db.get(models.InventoryAsset, int(scan.asset_id))

    if payload.action in ("missing", "move_location") and asset is None:
        raise HTTPException(404, "该编码对应的资产不存在")
    if payload.action == "move_location":
        assert asset is not None, "move_location 分支必须先确认资产存在（上面已 404）"
        if asset.warehouse_id is None or int(asset.warehouse_id) != int(order.warehouse_id):
            raise HTTPException(400, "跨库不能靠挪库位解决，请走调拨或客户退回")
        if payload.location_id is None:
            raise HTTPException(400, "请选择目标库位")
        if await db.get(models.WarehouseLocation, int(payload.location_id)) is None:
            raise HTTPException(404, "库位不存在")
        asset.location_id = int(payload.location_id)
    elif payload.action == "missing":
        assert asset is not None, "missing 分支必须先确认资产存在（上面已 404）"
        if asset.status != ASSET_IN_STOCK:
            raise HTTPException(400, f"资产状态为 {asset.status}，只有「在库」的才能置盘亏")
        asset.status = ASSET_MISSING
        asset.remark = f"{asset.remark}｜盘点 {order.order_no} 确认盘亏" if asset.remark else f"盘点 {order.order_no} 确认盘亏"
    elif payload.action == "adopt":
        if payload.material_id is None:
            raise HTTPException(400, "补录需要指定物料")
        # 重新生成新码（不沿用现场写的码）：现场码可能不符合编码规则与校验位
        created = await asset_service.allocate_assets_for_inbound(
            db, material_id=int(payload.material_id), warehouse_id=int(order.warehouse_id),
            location_id=None, qty=1, unit_cost=0,
            doc_type="stocktake", doc_id=int(order.id), doc_item_id=None,
        )
        if not created:
            raise HTTPException(400, "该物料不是「一物一码」，请改用数量盘点录入")
        new_asset = created[0]
        await _ensure_balance_rows(db, int(order.warehouse_id), [(int(payload.material_id), None)])
        bal = await _lock_balance(db, int(order.warehouse_id), int(payload.material_id), None)
        tq, ta = _apply_in(bal, _q4(Decimal("1")), _ZERO)
        _set_balance(bal, tq, ta)
        await _write_move(
            db, warehouse_id=int(order.warehouse_id), location_id=None,
            material_id=int(payload.material_id), biz_type="stocktake_adjust",
            qty_delta=_q4(Decimal("1")), amount_delta=_ZERO, unit_cost=_ZERO,
            balance_qty=tq, balance_amount=ta, user_id=user.id,
            doc_type="stocktake", doc_id=int(order.id), doc_no=order.order_no,
            remark=f"盘点 {order.order_no} 盘盈补录（原现场码 {code} → 新码 {new_asset.asset_code}）",
        )
        if scan is not None:
            scan.asset_id = int(new_asset.id)
        asset = new_asset
    elif payload.action not in ("ignore", "handle_elsewhere"):
        raise HTTPException(400, f"未知处理动作：{payload.action}")

    if scan is not None:
        scan.resolved_action = payload.action
        scan.resolved_at = _now()
        if payload.note:
            scan.note = payload.note
    await db.commit()
    return {
        "ok": True, "action": payload.action, "code": code,
        "asset_code": getattr(asset, "asset_code", None),
        "status": getattr(asset, "status", None),
    }


async def _assembly_read(db: AsyncSession, o: models.AssemblyOrder) -> schemas.AssemblyRead:
    item = schemas.AssemblyRead.model_validate(o)
    item.doc_title = "转换单" if o.is_conversion else "组装/拆解单"
    wh = await db.get(models.Warehouse, o.warehouse_id)
    item.warehouse_name = wh.name if wh else None
    pm = await db.get(models.Material, o.product_material_id)
    item.product_name = pm.name if pm else None
    rows = (await db.execute(
        select(models.AssemblyLine, models.Material.name, models.Material.code,
               models.InventoryAsset.asset_code)
        .join(models.Material, models.Material.id == models.AssemblyLine.material_id)
        .outerjoin(models.InventoryAsset, models.InventoryAsset.id == models.AssemblyLine.asset_id)
        .where(models.AssemblyLine.order_id == o.id)
        .order_by(models.AssemblyLine.direction.desc(), models.AssemblyLine.id)
    )).all()
    lines = []
    for ln, mname, mcode, acode in rows:
        lr = schemas.AssemblyLineRead.model_validate(ln)
        lr.material_name, lr.material_code, lr.asset_code = mname, mcode, acode
        lines.append(lr)
    item.lines = lines
    return item


@router.get("/assemblies", response_model=List[schemas.AssemblyRead], dependencies=[Depends(_READ)])
async def list_assemblies(limit: int = Query(50, ge=1, le=200),
                          warehouse_id: Optional[int] = Query(None, description="按仓筛选（组装/拆解是单仓单据）"),
                          db: AsyncSession = Depends(get_db)):
    stmt = select(models.AssemblyOrder).order_by(models.AssemblyOrder.id.desc()).limit(limit)
    if warehouse_id is not None:
        stmt = stmt.where(models.AssemblyOrder.warehouse_id == int(warehouse_id))
    rows = (await db.execute(stmt)).scalars().all()
    return [await _assembly_read(db, o) for o in rows]


@router.get("/assemblies/availability", response_model=schemas.AssemblyAvailability,
            dependencies=[Depends(_READ)])
async def assembly_availability(
    warehouse_id: int = Query(..., description="仓库 id（组装/拆解都是单仓动作）"),
    db: AsyncSession = Depends(get_db),
):
    """组装/拆解弹窗的候选清单 + 可做台数（**只在本仓口径**下计算）。

    逐项口径见 `assembly_service.availability` 的 docstring：组装按一层直接子件取最小，
    拆解按本仓在库码数 / 余额。返回全部有 BOM 的整机（含 `can_qty=0` 的），
    前端只显示 >0 的，其余用来解释「为什么一个都做不了」。
    """
    return await assembly_service.availability(db, warehouse_id=int(warehouse_id))


@router.get("/assemblies/{aid}", response_model=schemas.AssemblyRead, dependencies=[Depends(_READ)])
async def get_assembly(aid: int, db: AsyncSession = Depends(get_db)):
    o = await db.get(models.AssemblyOrder, aid)
    if o is None:
        raise HTTPException(404, "组装单不存在")
    return await _assembly_read(db, o)


@router.get("/assets/{aid}/cost-changes", response_model=List[schemas.AssetCostChangeRead],
            dependencies=[Depends(_READ)])
async def asset_cost_changes(aid: int, db: AsyncSession = Depends(get_db)):
    """资产成本变更历史（P4）：拆解重估会改写这个码的成本，必须能查「什么时候、依据哪张单」。"""
    if await db.get(models.InventoryAsset, aid) is None:
        raise HTTPException(404, "资产不存在")
    rows = (await db.execute(
        select(models.AssetCostChange)
        .where(models.AssetCostChange.asset_id == aid)
        .order_by(models.AssetCostChange.id.desc())
    )).scalars().all()
    return [schemas.AssetCostChangeRead.model_validate(r) for r in rows]


@router.post("/assemblies/preview", dependencies=[Depends(_POST)])
async def preview_assembly(
    payload: schemas.AssemblyCreate, db: AsyncSession = Depends(get_db),
):
    """拆解预检：列出零件用量与单价来源，算未分摊成本（缺口交人工填价）。

    只有一个缺口时给出 `suggested_unit_cost`（把未分摊成本全摊给它，唯一确定的分法）；
    多个缺口不给建议——怎么分没有客观依据。
    """
    if payload.assembly_type != "disassemble":
        raise HTTPException(400, "预检只用于拆解")
    return await assembly_service.preview_disassembly(
        db, warehouse_id=int(payload.warehouse_id),
        product_material_id=int(payload.product_material_id),
        asset_ids=payload.asset_ids, qty=Decimal(str(payload.qty)),
    )


@router.post("/assemblies", response_model=schemas.AssemblyRead, dependencies=[Depends(_POST)])
async def create_assembly(
    payload: schemas.AssemblyCreate, db: AsyncSession = Depends(get_db),
    user: models.User = Depends(get_current_user),
):
    """组装 / 拆解（R-0291 P4）。

    权限用 `warehouse:post`：它同时改变库存数量与金额、产出/消灭实物码，与过账同级。
    """
    if payload.assembly_type == "disassemble":
        order = await assembly_service.disassemble(
            db, warehouse_id=int(payload.warehouse_id),
            product_material_id=int(payload.product_material_id),
            asset_ids=payload.asset_ids, qty=Decimal(str(payload.qty)),
            component_prices=({int(k): Decimal(str(v)) for k, v in payload.component_prices.items()}
                              if payload.component_prices else None),
            user_id=user.id, remark=payload.remark,
        )
    else:
        order = await assembly_service.assemble(
            db, warehouse_id=int(payload.warehouse_id),
            product_material_id=int(payload.product_material_id),
            qty=payload.qty, user_id=user.id, remark=payload.remark,
            labor_cost=Decimal(str(payload.labor_cost or 0)),
            labor_note=payload.labor_note,
        )
    return await _assembly_read(db, order)


