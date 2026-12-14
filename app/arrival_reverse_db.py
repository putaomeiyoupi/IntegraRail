# -*- coding: utf-8 -*-
"""供需匹配 v6：采购到货 → 供货到货的 **DB 写入层**（路由层同事务调用，不 commit）。

设计真源：`docs/system_design_supply_demand_match_v6_2026-11-12.md` §3
纯计算在 `app/arrival_cover.py` / `app/arrival_reverse.py`，本模块只负责取数、落库。

✅ **状态：已接线**（v6 整批切换，2026-11-12）。

两次单独接线的失败已确证「自动反推与人工录入不可并存」：
1. 自动单据累加 `arrived_qty` ⇒ `supply_arrive_guard`（按 `supply_shipments`
   `kind='arrive'` 求和）额度被吃满 ⇒ `back` 29 红（人工录到货 400）；
2. 「已有自动单据则幂等返回」⇒ 跳过 claim 写入并触发数量链 23514 ⇒ `back` 27 红。

⇒ 本函数与「人工到货入口下线 + 认领两表/端点/前端删除 + P4b 用例重写」
在同一切换批次生效，不存在过渡态。`app/routers/purchase.py::create_arrival`
在 `flush` 后、`commit` 前调用，共享同一事务。

手工采购单（`purchase_arrivals.purchase_order_id IS NULL` 或
`purchase_orders.supply_shipment_id IS NULL`）直接跳过 —— C4 合法形态，不反推。

作废回退：`rollback_reverse_for_purchase_arrival()`（作废采购到货）与
`release_sources_for_shipment()`（作废供货到货）按设计稿 §3 承担。
"""
from __future__ import annotations

from decimal import Decimal

from fastapi import HTTPException
from sqlalchemy import delete, func, select, text

from . import models
from .arrival_reverse import plan_reverse
from .arrival_reverse import _d as _dec
from .constants import ASSET_IN_STOCK, DOC_ASSET_DELIVER
from .doc_void import mark_voided
from .numbering_alloc import allocate_no
from . import stock_reservation, warehouse_movement
from .warehouse_bom import active_edges

_ZERO = Decimal("0")


async def auto_reverse_supply_arrival(db, purchase_arrival_id: int, user_id: int):
    """采购到货写入后、同一事务内反推；返回新建的 `SupplyShipment` 或 `None`。

    调用方负责唯一一次 `commit()`；本函数不提交、不刷新返回对象。
    """
    arr = await db.get(models.PurchaseArrival, int(purchase_arrival_id))
    if arr is None or arr.voided_at is not None or arr.purchase_order_id is None:
        return None
    po = await db.get(models.PurchaseOrder, int(arr.purchase_order_id))
    if po is None or po.voided_at is not None or po.supply_shipment_id is None:
        return None

    # 锁住供货下单行：同一 ship 的并发采购到货串行，避免两笔同时算出同一 delta 而重复建单。
    ship = (await db.execute(
        select(models.SupplyShipment).where(
            models.SupplyShipment.id == int(po.supply_shipment_id)
        ).with_for_update()
    )).scalar_one_or_none()
    if ship is None or ship.voided_at is not None or ship.kind != "order":
        return None

    s_item = await db.get(models.SupplyItem, int(ship.item_id))
    if s_item is None:
        return None
    mat = await db.get(models.Material, int(s_item.material_id))
    is_whole = bool(mat.is_whole_unit) if mat is not None else True
    root = int(s_item.material_id)

    pos = (await db.execute(
        select(models.PurchaseOrder).where(
            models.PurchaseOrder.supply_shipment_id == ship.id,
            models.PurchaseOrder.voided_at.is_(None),
        )
    )).scalars().all()
    po_ids = [int(p.id) for p in pos]
    if not po_ids:
        return None

    arrivals = (await db.execute(
        select(models.PurchaseArrival).where(
            models.PurchaseArrival.purchase_order_id.in_(po_ids),
            models.PurchaseArrival.voided_at.is_(None),
        ).order_by(models.PurchaseArrival.id)
    )).scalars().all()
    if not arrivals:
        return None

    consumed = dict((await db.execute(
        select(
            models.SupplyArrivalSource.purchase_arrival_id,
            func.coalesce(func.sum(models.SupplyArrivalSource.qty_pieces), 0),
        ).where(
            models.SupplyArrivalSource.purchase_arrival_id.in_(
                [int(a.id) for a in arrivals]
            )
        ).group_by(models.SupplyArrivalSource.purchase_arrival_id)
    )).all())

    rows = []
    for a in arrivals:
        pi = await db.get(models.PurchaseItem, int(a.item_id))
        if pi is None or pi.deleted_at is not None:
            continue
        # 「剩余可用件数」已扣除 sources 里被消费掉的部分
        available = _dec(a.qty) - _dec(consumed.get(int(a.id), 0))
        if available > 0:
            rows.append({
                "id": int(a.id),
                "material_id": int(pi.material_id),
                "available": available,
            })
    if not rows:
        return None

    edges = await active_edges(db)
    # ⚠️ available 已扣除历史消费 ⇒ already_generated 必须传 0。
    # 若再减「已生成套数」会把同一次消费扣两遍，第二笔到货会算出负 delta 而不建单。
    plan = plan_reverse(edges, rows, root, already_generated=_ZERO,  # type: ignore[arg-type]  # rows 是 dict 列表，plan_reverse 收 Mapping
                        is_whole_unit=is_whole)
    delta = plan["delta_sets"]
    if delta <= 0 or not plan["sources"]:
        return None

    sc = await db.get(models.SupplyContract, int(ship.contract_id))
    no = await allocate_no(db, "SA", contract_no=(sc.contract_no if sc else None))
    new_ship = models.SupplyShipment(
        contract_id=ship.contract_id,
        item_id=ship.item_id,
        shipment_no=no,
        kind="arrive",
        qty=delta,
        shipment_date=arr.arrival_date,
        parent_shipment_id=ship.id,
        order_no=ship.shipment_no,
        to_warehouse_id=ship.to_warehouse_id,
        from_warehouse_id=arr.from_warehouse_id,
        created_by=user_id,
        fulfillment="purchase",
    )
    db.add(new_ship)
    await db.flush()   # 取 new_ship.id 写 sources；不 commit

    for s in plan["sources"]:
        db.add(models.SupplyArrivalSource(
            supply_shipment_id=int(new_ship.id),
            purchase_arrival_id=int(s["purchase_arrival_id"]),
            qty_pieces=Decimal(str(s["qty_pieces"])),
            qty_per_snapshot=Decimal(str(s["qty_per_snapshot"])),
        ))
    # v7：自动到货同样要“绑定 + 挂码”——从来源采购到货的移动单里挑同物料、在库、
    # 未分配的实物码，绑定到本合同，并挂到这张供货到货单上。
    await _bind_assets_to_arrival(db, new_ship, s_item, plan, delta)
    mat = await db.get(models.Material, int(s_item.material_id))
    if mat is not None and (mat.tracking_mode or "quantity") != "serial":
        # 数量物料没有码：到货即占用可用量（一物一码由码绑定承担预留）
        await stock_reservation.reserve(
            db, material_id=int(s_item.material_id), warehouse_id=int(arr.warehouse_id),
            supply_item_id=int(s_item.id), supply_shipment_id=int(new_ship.id),
            qty=delta, user_id=user_id,
        )

    # 完整切换后本函数就是唯一的到货写入点，数量链由这里累加。
    # ⚠️ 在人工入口下线之前不要接线：supply_arrive_guard 会按单据表把额度算满。
    await db.execute(
        text("UPDATE supply_items SET arrived_qty = "
             "round(CAST(arrived_qty + :q AS NUMERIC), 4) WHERE id = :iid"),
        {"q": delta, "iid": int(s_item.id)},
    )
    return new_ship


async def _bind_assets_to_arrival(db, ship, s_item, plan, qty) -> int:
    """把自动供货到货绑到具体实物码（一物一码）；数量物料没有码则跳过。"""
    want = int(qty)
    if want <= 0:
        return 0
    taken: set[int] = set()
    bound = 0
    cust = await db.get(models.SupplyContract, int(ship.contract_id))
    customer_id = int(cust.customer_id) if cust is not None else None
    for s in plan.get("sources", []):
        if bound >= want:
            break
        mv = await warehouse_movement.movement_of_source(
            db, "purchase_arrival", int(s["purchase_arrival_id"])
        )
        if mv is None:
            continue
        rows = (await db.execute(
            select(models.InventoryAsset)
            .join(models.WhDocAsset, models.WhDocAsset.asset_id == models.InventoryAsset.id)
            .where(
                models.WhDocAsset.doc_type == "movement",
                models.WhDocAsset.doc_id == int(mv.id),
                models.InventoryAsset.material_id == int(s_item.material_id),
                models.InventoryAsset.status == ASSET_IN_STOCK,
                models.InventoryAsset.contract_id.is_(None),
            )
            .order_by(models.InventoryAsset.id)
            .with_for_update()
        )).scalars().all()
        for a in rows:
            if bound >= want or int(a.id) in taken:
                break
            a.contract_id = int(ship.contract_id)
            a.customer_id = customer_id
            a.allocated_supply_contract_id = int(ship.contract_id)
            db.add(models.WhDocAsset(
                doc_type="supply_arrival", doc_id=int(ship.id), doc_item_id=None,
                asset_id=int(a.id), role=DOC_ASSET_DELIVER,
            ))
            taken.add(int(a.id)); bound += 1
    return bound


async def release_sources_for_shipment(db, supply_shipment_id: int) -> int:
    """作废**供货到货单**时释放其来源行，让采购到货件数回到池中（设计稿 §3）。

    只删 `supply_arrival_sources`；`supply_items.arrived_qty` 的回退由调用方
    `revert_supply_item_qty` 承担（与创建时的累加严格对称）。
    """
    res = await db.execute(
        delete(models.SupplyArrivalSource).where(
            models.SupplyArrivalSource.supply_shipment_id == int(supply_shipment_id)
        )
    )
    return int(res.rowcount or 0)


async def rollback_reverse_for_purchase_arrival(
    db, purchase_arrival_id: int, user_id: int, reason: str
) -> int:
    """作废**采购到货**时回退它派生的供货到货单；返回被作废的派生单据数。

    设计稿 §3「作废 / 删除回退」：
    - 一张自动到货单可由多张采购到货凑套 ⇒ 作废任一来源必须**整单回退**，
      并释放该单的全部 sources（其余来源的件数回到池，可被后续反推重新消费）；
    - 已移交 / 已计价的派生单据 ⇒ 400 拒绝（R-0239 下游未作废时拒绝），
      由用户先处理下游，不静默级联作废用户创建的单据；
    - 守恒在应用层先查后拦，不依赖 23514 延迟触发器。

    调用方负责唯一一次 `commit()`；本函数不提交。
    """
    ship_ids = [int(r) for r in (await db.execute(
        select(models.SupplyArrivalSource.supply_shipment_id)
        .where(models.SupplyArrivalSource.purchase_arrival_id == int(purchase_arrival_id))
        .distinct()
    )).scalars().all()]
    if not ship_ids:
        return 0

    ships = (await db.execute(
        select(models.SupplyShipment).where(
            models.SupplyShipment.id.in_(ship_ids),
            models.SupplyShipment.voided_at.is_(None),
        )
    )).scalars().all()

    for ship in ships:
        used = await db.scalar(
            select(func.count(models.TransferRecord.id)).where(
                models.TransferRecord.shipment_id == ship.id,
                models.TransferRecord.voided_at.is_(None),
            )
        )
        if used:
            raise HTTPException(
                status_code=400,
                detail=f"采购到货派生的供货到货单 {ship.shipment_no} 已有移交记录，"
                       "请先作废移交再作废该采购到货",
            )
        priced = await db.scalar(text(
            "SELECT count(*) FROM pricing_applies p, jsonb_array_elements(p.items) e "
            "WHERE p.voided_at IS NULL AND (e->>'item_id')::int = :iid"
        ), {"iid": int(ship.item_id)})
        if priced:
            raise HTTPException(
                status_code=400,
                detail=f"供货明细已存在未作废的计价申请，无法回退 {ship.shipment_no}；"
                       "请先处理计价申请",
            )

    for ship in ships:
        await db.execute(
            text("UPDATE supply_items SET arrived_qty = "
                 "round(CAST(arrived_qty - :q AS NUMERIC), 4) WHERE id = :iid"),
            {"q": ship.qty, "iid": int(ship.item_id)},
        )
        await stock_reservation.release_shipment(db, int(ship.id))
        await mark_voided(
            db, ship, ship.shipment_no,
            reason=f"来源采购到货作废：{reason}"[:200], actor_id=user_id,
        )

    # 整单释放：包括其它共同凑套的采购到货来源
    await db.execute(
        delete(models.SupplyArrivalSource).where(
            models.SupplyArrivalSource.supply_shipment_id.in_(ship_ids)
        )
    )
    return len(ships)
