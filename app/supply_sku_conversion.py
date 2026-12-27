# -*- coding: utf-8 -*-
"""v7 P4：同合同 SKU 转换（散件到货 → 成品到货，唯一允许合同货组装的例外）。"""
from __future__ import annotations

from datetime import date, datetime, timezone
from decimal import Decimal
from typing import Optional, Sequence

from fastapi import HTTPException
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from . import assembly_service, models, warehouse_movement as wmv
from .inventory_actions import stock_in
from .constants import ASSET_IN_STOCK, DOC_ASSET_DELIVER, FULFILLMENT_PENDING, FULFILLMENT_STOCK, SKU_CONVERSION_COMPLETED, SKU_CONVERSION_VOIDED
from .numbering_alloc import allocate_no


def _q(v) -> Decimal:
    return Decimal(str(v or 0)).quantize(Decimal("0.0001"))


async def _finished_order(db, contract_id: int, item_id: int):
    rows = (await db.execute(
        select(models.SupplyShipment).where(
            models.SupplyShipment.contract_id == int(contract_id),
            models.SupplyShipment.item_id == int(item_id),
            models.SupplyShipment.kind == "order",
            models.SupplyShipment.voided_at.is_(None),
            models.SupplyShipment.fulfillment_plan.in_((FULFILLMENT_PENDING, FULFILLMENT_STOCK)),
        ).order_by(models.SupplyShipment.id)
    )).scalars().all()
    for o in rows:
        arrived = await db.scalar(
            select(func.coalesce(func.sum(models.SupplyShipment.qty), 0)).where(
                models.SupplyShipment.parent_shipment_id == o.id,
                models.SupplyShipment.kind == "arrive",
                models.SupplyShipment.voided_at.is_(None),
            )
        )
        if _q(o.qty) > _q(arrived) + Decimal("0.0001"):
            return o
    return None


async def _free_arrivals(db, contract_id: int, item_id: int, need: Decimal):
    rows = (await db.execute(
        select(models.SupplyShipment).where(
            models.SupplyShipment.contract_id == int(contract_id),
            models.SupplyShipment.item_id == int(item_id),
            models.SupplyShipment.kind == "arrive",
            models.SupplyShipment.voided_at.is_(None),
        ).order_by(models.SupplyShipment.id).with_for_update()
    )).scalars().all()
    left, picks = need, []
    for a in rows:
        transferred = await db.scalar(
            select(func.coalesce(func.sum(models.TransferRecord.qty), 0)).where(
                models.TransferRecord.shipment_id == a.id,
                models.TransferRecord.voided_at.is_(None),
            )
        )
        free = _q(a.qty) - _q(transferred)
        if free <= 0:
            continue
        take = min(free, left)
        picks.append((a, take))
        left -= _q(take)
        if left <= 0:
            break
    if left > 0:
        raise HTTPException(
            400, f"子件到货可转换数量不足：仍需 {left}，请先确认到货或检查是否已移交",
        )
    return picks


async def convert(
    db: AsyncSession, *, contract: models.SupplyContract,
    from_item: models.SupplyItem, to_item: models.SupplyItem, qty,
    asset_ids: Sequence[int], warehouse_id: int, arrival_date: date,
    user_id: Optional[int], remark: Optional[str] = None,
) -> models.SupplySkuConversion:
    q = _q(qty)
    if q <= 0 or q != int(q):
        raise HTTPException(400, "转换套数必须为正整数")
    if from_item.id == to_item.id:
        raise HTTPException(400, "子件与成品不能是同一条明细")
    if from_item.contract_id != contract.id or to_item.contract_id != contract.id:
        raise HTTPException(400, "子件/成品必须属于本合同")
    if from_item.deleted_at or to_item.deleted_at:
        raise HTTPException(400, "明细已删除")

    order = await _finished_order(db, contract.id, to_item.id)
    if order is None:
        raise HTTPException(400, "成品明细没有未到货的「待定/库存销售」供货下单，请先建单")

    comps = await assembly_service._direct_components(db, to_item.material_id)  # noqa: SLF001
    per = next((p for cid, p in comps if int(cid) == int(from_item.material_id)), None)
    if per is None:
        raise HTTPException(400, "子件不在成品的 BOM 直接组成中，不能转换")
    need = _q(Decimal(str(per)) * q)
    ids = [int(x) for x in asset_ids]
    if len(ids) != int(need):
        raise HTTPException(400, f"需选择 {int(need)} 个子件实物码，实际 {len(ids)}")

    picks = await _free_arrivals(db, contract.id, from_item.id, need)
    if order.fulfillment_plan == FULFILLMENT_PENDING:
        order.fulfillment_plan = FULFILLMENT_STOCK

    # commit=False：组装只 flush，不中途提交；本函数后续到货/转换记录写入完成由路由唯一 commit，
    # 任一步失败整体回滚（§0.3 写前校验/单事务；原来中途提交会留在半截组装单）。
    asm = await assembly_service.assemble(
        db, warehouse_id=int(warehouse_id), product_material_id=int(to_item.material_id),
        qty=q, user_id=user_id, remark=remark or "同合同 SKU 转换",
        allow_contract=True, contract_id=int(contract.id), asset_ids=ids,
        is_conversion=True, commit=False,
    )

    # 产出码 → 成品到货单
    prod_assets = (await db.execute(
        select(models.AssemblyLine.asset_id).where(
            models.AssemblyLine.order_id == asm.id,
            models.AssemblyLine.direction == "in",
            models.AssemblyLine.asset_id.is_not(None),
        )
    )).scalars().all()
    ship = models.SupplyShipment(
        contract_id=int(contract.id), item_id=int(to_item.id), kind="arrive",
        parent_shipment_id=int(order.id), order_no=order.shipment_no,
        shipment_no=await allocate_no(db, "SA", contract_no=contract.contract_no),
        qty=q, shipment_date=arrival_date, from_warehouse_id=int(warehouse_id),
        to_warehouse_id=order.to_warehouse_id, fulfillment=order.fulfillment,
        fulfillment_plan=None, remark=remark or "同合同 SKU 转换", created_by=user_id,
    )
    db.add(ship)
    await db.flush()
    ship_id = ship.id
    assert ship_id is not None
    for aid in prod_assets:
        if aid is None:
            continue
        db.add(models.WhDocAsset(
            doc_type="supply_arrival", doc_id=int(ship_id), doc_item_id=None,
            asset_id=int(aid), role=DOC_ASSET_DELIVER,
        ))

    # 到货量内部转移
    await db.execute(
        text("UPDATE supply_items SET arrived_qty=round(CAST(arrived_qty - :q AS NUMERIC),4) "
             "WHERE id=:iid"), {"q": need, "iid": int(from_item.id)})
    await db.execute(
        text("UPDATE supply_items SET arrived_qty=round(CAST(arrived_qty + :q AS NUMERIC),4) "
             "WHERE id=:iid"), {"q": q, "iid": int(to_item.id)})
    for a, take in picks:
        a.qty = _q(a.qty) - _q(take)

    rec = models.SupplySkuConversion(
        contract_id=int(contract.id), assembly_order_id=int(asm.id),
        from_item_id=int(from_item.id), to_item_id=int(to_item.id),
        from_qty=need, to_qty=q,
        from_arrival_ids=[int(a.id) for a, _ in picks],
        # B3-04：记下逐张扣减额（作废时按此回补，不再把全部加回第一张）
        from_arrival_split=[[int(a.id), str(_q(take))] for a, take in picks],
        to_arrival_id=int(ship.id), status=SKU_CONVERSION_COMPLETED, created_by=user_id,
    )
    db.add(rec)
    await db.flush()
    return rec


async def void_conversion(
    db: AsyncSession, *, contract: models.SupplyContract,
    rec: models.SupplySkuConversion, reason: str, user_id: int,
) -> models.SupplySkuConversion:
    """作废转换：反向组装（成品消耗、子件回库）+ 到货量回退 + 到货单恢复。不 commit。"""
    if rec.contract_id != contract.id:
        raise HTTPException(404, "转换记录不属于本合同")
    if rec.voided_at is not None or rec.status != SKU_CONVERSION_COMPLETED:
        raise HTTPException(400, "该转换已作废")
    asm = await db.get(models.AssemblyOrder, int(rec.assembly_order_id))
    if asm is None:
        raise HTTPException(400, "转换对应的组装单不存在")
    to_arr = await db.get(models.SupplyShipment, int(rec.to_arrival_id)) if rec.to_arrival_id else None
    if to_arr is not None and to_arr.voided_at is None:
        tr = await db.scalar(
            select(func.count(models.TransferRecord.id)).where(
                models.TransferRecord.shipment_id == to_arr.id,
                models.TransferRecord.voided_at.is_(None),
            )
        )
        if tr:
            raise HTTPException(400, "成品到货已有移交，不能作废转换；请先作废移交")

    prod_ids = [int(x) for x in (await db.execute(
        select(models.AssemblyLine.asset_id).where(
            models.AssemblyLine.order_id == asm.id,
            models.AssemblyLine.direction == "in",
            models.AssemblyLine.asset_id.is_not(None),
        )
    )).scalars().all() if x is not None]
    comp_lines = (await db.execute(
        select(models.AssemblyLine).where(
            models.AssemblyLine.order_id == asm.id,
            models.AssemblyLine.direction == "out",
            models.AssemblyLine.asset_id.is_not(None),
        )
    )).scalars().all()
    if not prod_ids:
        raise HTTPException(400, "转换没有产出实物码，不能反推")
    for aid in prod_ids:
        a = await db.get(models.InventoryAsset, int(aid), with_for_update=True)
        if a is None or a.status != ASSET_IN_STOCK or a.contract_id != contract.id:
            raise HTTPException(400, f"成品码 {getattr(a, 'asset_code', aid)} 已不在库/已移交，不能作废")

    from_item = await db.get(models.SupplyItem, int(rec.from_item_id))
    to_item = await db.get(models.SupplyItem, int(rec.to_item_id))
    if from_item is None or to_item is None:
        raise HTTPException(400, "转换明细不存在")

    # 成品出库（反向组装消耗）
    await wmv.consume_serial_assets(
        db, warehouse_id=int(asm.warehouse_id), material_id=int(to_item.material_id),
        qty=_q(rec.to_qty), doc_type="sku_conversion_void", doc_id=int(rec.id),
        doc_no=asm.order_no, user_id=user_id, biz_type="out_assemble",
        supply_contract_id=int(contract.id), asset_ids=prod_ids,
        remark=reason[:200],
    )
    # 子件回库：原码恢复在库 + 统一入库动作（一物一码动台账+事件流水；数量物料加余额）
    comp_amount = sum((_q(ln.amount or 0) for ln in comp_lines), Decimal("0"))
    need = _q(rec.from_qty)
    comp_wh = await db.get(models.Warehouse, int(asm.warehouse_id))
    if comp_wh is None:
        raise HTTPException(400, "转换对应组装单的仓库不存在")
    restore: list[models.InventoryAsset] = []
    for ln in comp_lines:
        if ln.asset_id is None:
            continue
        a = await db.get(models.InventoryAsset, int(ln.asset_id), with_for_update=True)
        if a is not None:
            restore.append(a)
    await stock_in(
        db, warehouse=comp_wh, location_id=None, material_id=int(from_item.material_id),
        qty=need, amount=comp_amount, unit_cost=(comp_amount / need) if need else Decimal("0"),
        biz_type="in_assemble", doc_type="sku_conversion_void", doc_id=int(rec.id),
        doc_no=asm.order_no, user_id=user_id, entry_origin="auto",
        supply_contract_id=int(contract.id), remark=reason[:200],
        assets=restore or None,
        asset_attrs={"status": ASSET_IN_STOCK, "parent_asset_id": None} if restore else None,
    )

    # 到货量回退：子件回、成品减
    await db.execute(
        text("UPDATE supply_items SET arrived_qty=round(CAST(arrived_qty + :q AS NUMERIC),4) WHERE id=:iid"),
        {"q": need, "iid": int(from_item.id)})
    await db.execute(
        text("UPDATE supply_items SET arrived_qty=round(CAST(arrived_qty - :q AS NUMERIC),4) WHERE id=:iid"),
        {"q": _q(rec.to_qty), "iid": int(to_item.id)})
    # B3-04：子件到货数量按「逐张扣减额」回补（跨多张到货时各回各的）
    split = rec.from_arrival_split or []
    if split:
        for pair in split:
            try:
                aid_s, q_s = int(pair[0]), Decimal(str(pair[1]))
            except (TypeError, ValueError, IndexError):
                continue
            src = await db.get(models.SupplyShipment, aid_s, with_for_update=True)
            if src is not None:
                src.qty = _q(src.qty) + _q(q_s)
    elif rec.from_arrival_ids:
        # 历史单（无逐张明细）：回退旧行为（全部加回第一张）
        src = await db.get(models.SupplyShipment, int(rec.from_arrival_ids[0]), with_for_update=True)
        if src is not None:
            src.qty = _q(src.qty) + need
    if to_arr is not None:
        to_arr.qty = Decimal("0")
        to_arr.voided_at = datetime.now(timezone.utc)
        to_arr.void_reason = ("转换作废：" + reason)[:200]
    rec.status = SKU_CONVERSION_VOIDED
    rec.voided_at = datetime.now(timezone.utc)
    await db.flush()
    return rec


async def preview_convert(
    db: AsyncSession, *, contract: models.SupplyContract,
    from_item: models.SupplyItem, to_item: models.SupplyItem, qty,
) -> dict:
    """转换预检：只回答「能不能转、需要几个子件码」，不写库。"""
    try:
        q = _q(qty)
        if q <= 0 or q != int(q):
            raise HTTPException(400, "转换套数必须为正整数")
        if from_item.contract_id != contract.id or to_item.contract_id != contract.id:
            raise HTTPException(400, "子件/成品必须属于本合同（不允许跨合同转换）")
        if from_item.id == to_item.id:
            raise HTTPException(400, "子件与成品不能是同一条明细")
        order = await _finished_order(db, contract.id, to_item.id)
        if order is None:
            raise HTTPException(400, "成品明细没有未到货的「待定/库存销售」供货下单")
        comps = await assembly_service._direct_components(db, to_item.material_id)  # noqa: SLF001
        per = next((p for cid, p in comps if int(cid) == int(from_item.material_id)), None)
        if per is None:
            raise HTTPException(400, "子件不在成品的 BOM 直接组成中")
        need = _q(Decimal(str(per)) * q)
        await _free_arrivals(db, contract.id, from_item.id, need)
        return {"can_convert": True, "required_assets": int(need), "reason": None}
    except HTTPException as exc:
        return {"can_convert": False, "required_assets": 0, "reason": str(exc.detail)}
