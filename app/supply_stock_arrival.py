# -*- coding: utf-8 -*-
"""v7：从库存确认供货到货（一物一码选码 / 数量记账按量占用预留）。

供货到货不产生库存移动 —— 货已经在仓库里（纯采购入库 / 组装产出 / 拆分产出），
本服务只做三件事：
  1. 一物一码：选中的实物码绑定到本合同/客户；数量记账物料：占用可用量（库存预留）；
  2. 生成一张供货到货单（挂供货下单）；
  3. 把码挂到到货单上（供“绑必有到货”不变量与追溯查询）。

2026-12-29（定履约复核）：待定单经「从库存到货」转为库存销售时，同时写
`fulfillment_plan='stock'` 与 `fulfillment='stock'`，并把目的仓收敛为该合同客户的仓
（库存销售只能是「我方仓 → 客户仓」；否则后续移交会按采购供货规则误判）。
"""
from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Optional, Sequence

from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from . import models, stock_reservation
from . import warehouse_service as wh_service
from .constants import (
    ASSET_IN_STOCK, DOC_ASSET_DELIVER, FULFILLMENT_PURCHASE, FULFILLMENT_STOCK,
)
from .number_checks import supply_arrive_guard
from .numbering_alloc import allocate_no


async def create_stock_arrival(
    db: AsyncSession,
    *,
    contract: models.SupplyContract,
    item: models.SupplyItem,
    order: models.SupplyShipment,
    asset_ids: Optional[Sequence[int]] = None,
    qty: Optional[Decimal] = None,
    arrival_date: date,
    warehouse_id: int,
    user_id: Optional[int],
    remark: Optional[str] = None,
) -> models.SupplyShipment:
    """选在库、未分配的同物料实物码 → 生成供货到货。不 commit。"""
    material = await db.get(models.Material, int(item.material_id))
    if material is None:
        raise HTTPException(400, "物资不存在")
    serial = (material.tracking_mode or "quantity") == "serial"
    ids = [int(x) for x in (asset_ids or [])]
    if serial:
        if not ids:
            raise HTTPException(400, "请选择要确认到货的实物码")
        if qty is not None:
            raise HTTPException(400, "一物一码物料按码到货，不要再传数量")
    else:
        if ids:
            raise HTTPException(400, "数量记账物料按数量到货，不能选实物码")
        if qty is None or Decimal(str(qty)) <= 0:
            raise HTTPException(400, "请填写到货数量")
    if len(set(ids)) != len(ids):
        raise HTTPException(400, "实物码重复")
    if (order.kind or "") != "order":
        raise HTTPException(400, "只能挂供货下单行确认到货")
    if order.voided_at is not None:
        raise HTTPException(400, "该供货下单已作废")
    if order.item_id != item.id or item.contract_id != contract.id:
        raise HTTPException(400, "供货下单/明细不属于本合同")
    plan = (order.fulfillment_plan or FULFILLMENT_STOCK)
    if plan == FULFILLMENT_PURCHASE:
        raise HTTPException(
            400, "该下单履约方式为「采购同物料」，到货只能由采购到货自动生成，不能从库存确认",
        )

    qty = Decimal(len(ids)) if serial else Decimal(str(qty))
    await supply_arrive_guard(db, contract.id, order.id, qty)
    if not serial:
        # B6-01：锁余额行后再读可用量（与 reserve 同事务），跨合同并发到货不会各自通过校验
        avail = await stock_reservation.available_qty(
            db, int(item.material_id), int(warehouse_id), lock=True)
        if avail + Decimal("0.0001") < qty:
            raise HTTPException(
                400,
                f"可用库存不足：需 {qty}，当前可用 {avail}（已扣除其它供货预留）",
            )

    assets: list[models.InventoryAsset] = []
    if serial:
        assets = list((await db.execute(
            select(models.InventoryAsset)
            .where(models.InventoryAsset.id.in_(ids))
            .with_for_update()
        )).scalars().all())
        if len(assets) != len(ids):
            raise HTTPException(400, "选中的实物码中有不存在的记录")
    for a in assets:
        if int(a.material_id) != int(item.material_id):
            raise HTTPException(400, f"实物码 {a.asset_code} 不是本供货明细的物料")
        if a.status != ASSET_IN_STOCK:
            raise HTTPException(400, f"实物码 {a.asset_code} 状态为 {a.status}，只有在库可确认到货")
        if a.contract_id is not None:
            raise HTTPException(400, f"实物码 {a.asset_code} 已归属供货合同 #{a.contract_id}，不能重复到货")
        if a.warehouse_id is None or int(a.warehouse_id) != int(warehouse_id):
            raise HTTPException(400, f"实物码 {a.asset_code} 不在所选仓库")

    # 2026-12-29（定履约复核）：所选仓库必须是我方启用仓（API 直连也兜底）
    wh = await db.get(models.Warehouse, int(warehouse_id))
    if wh is None or not wh.is_active:
        raise HTTPException(status_code=400, detail="所选仓库不存在或已停用，不能从库存到货")
    if (wh.owner_type or "") != models.OWNER_SELF:
        raise HTTPException(status_code=400, detail="从库存到货必须选择我方仓")
    # 待定的单在这里定成「从库存到货」；stock 保持；历史 NULL 也按 stock 处理。
    # 同时补 fulfillment='stock'（移交/仓库侧读该字段判定走库存销售规则），并把目的仓
    # 收敛为该客户的仓（库存销售只允许 我方仓 → 客户仓）。
    if plan != FULFILLMENT_PURCHASE:
        order.fulfillment_plan = FULFILLMENT_STOCK
        order.fulfillment = FULFILLMENT_STOCK
        tw = await db.get(models.Warehouse, int(order.to_warehouse_id)) if order.to_warehouse_id else None
        if (tw is None or (tw.owner_type or "") != "customer" or tw.owner_customer_id is None
                or int(tw.owner_customer_id) != int(contract.customer_id)):
            cust_wh = await wh_service.ensure_party_warehouse(
                db, owner_type="customer", owner_id=int(contract.customer_id))
            if cust_wh is None:
                raise HTTPException(400, "该客户没有可用仓：请到客户档案重新保存一次以生成虚拟仓")
            order.to_warehouse_id = int(cust_wh.id)

    no = await allocate_no(db, "SA", contract_no=contract.contract_no)
    ship = models.SupplyShipment(
        contract_id=int(contract.id), item_id=int(item.id), kind="arrive",
        parent_shipment_id=int(order.id), order_no=order.shipment_no,
        shipment_no=no, qty=qty, shipment_date=arrival_date,
        from_warehouse_id=int(warehouse_id), to_warehouse_id=order.to_warehouse_id,
        fulfillment=order.fulfillment, fulfillment_plan=None,
        remark=remark, created_by=user_id,
    )
    db.add(ship)
    await db.flush()

    await db.execute(
        text("UPDATE supply_items SET arrived_qty = round(CAST(arrived_qty + :q AS NUMERIC), 4) "
             "WHERE id = :iid"), {"q": qty, "iid": int(item.id)}
    )
    if not serial:
        await stock_reservation.reserve(
            db, material_id=int(item.material_id), warehouse_id=int(warehouse_id),
            supply_item_id=int(item.id), supply_shipment_id=int(ship.id),
            qty=qty, user_id=user_id,
        )
    for a in assets:
        a.contract_id = int(contract.id)
        a.customer_id = int(contract.customer_id)
        a.allocated_supply_contract_id = int(contract.id)
        db.add(models.WhDocAsset(
            doc_type="supply_arrival", doc_id=int(ship.id), doc_item_id=None,
            asset_id=int(a.id), role=DOC_ASSET_DELIVER,
        ))
    await db.flush()
    return ship
