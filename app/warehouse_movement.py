"""统一移动服务（v4 §2 / §8）：所有库存移动 = 出(源仓) + 入(目的仓)。

只有两种库存原语：入库 / 出库。调拨、采购、供货、移交都是移动的**业务分类**：

| 两端所有者 | movement_type | 出现在 |
|---|---|---|
| 我方 → 我方 | transfer | 仓库管理模块（两步） |
| 供应商 → 我方/客户 | procurement | 采购到货 / 供货到货（一步） |
| 我方 → 客户 | delivery | 供货移交（一步） |

⚠️ 事务边界归调用方：本模块只 flush，不 commit。
⚠️ 供应商源仓允许负库存（采购发出量台账，余额为负，UI 取绝对值）。
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional, Sequence

from .domain_errors import ConflictError, InvalidError, NotFoundError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from . import models
from .constants import (
    ASSET_CONSUMED, ASSET_DELIVERED, ASSET_IN_STOCK, ASSET_IN_TRANSIT, ASSET_SCRAPPED,
    DOC_ASSET_DELIVER,
    TRANSFER_DRAFT, TRANSFER_POSTED, TRANSFER_RECEIVED, TRANSFER_SHIPPED, TRANSFER_VOID,
)
from . import asset_service
# 库存原语的唯一实现在 `inventory_actions`（B5-24 方案 C′：入库 / 出库 只此两条路）。
# 此处 re-export 保留既有导入路径（routers 仍从本模块取 apply_in / avg_cost 等）。
from .inventory_actions import (  # noqa: F401
    NewAssets, apply_in, apply_out_normal, apply_out_supplier, avg_cost,
    contracts_of_source, ensure_balance_rows, lock_balance, lock_balances_sorted,
    set_balance, stock_adjust, stock_in, stock_out,
)

_ZERO = Decimal(0)
_Q2 = Decimal("0.01")
_Q4 = Decimal("0.0001")
_Q6 = Decimal("0.000001")


def _d(x) -> Decimal:
    return Decimal(str(x or 0))


def _q2(x) -> Decimal:
    return _d(x).quantize(_Q2, rounding=ROUND_HALF_UP)


def _q4(x) -> Decimal:
    return _d(x).quantize(_Q4, rounding=ROUND_HALF_UP)


def _q6(x) -> Decimal:
    return _d(x).quantize(_Q6, rounding=ROUND_HALF_UP)


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ============================== 移动单 ==============================
async def consume_serial_assets(
    db: AsyncSession,
    *,
    warehouse_id: int,
    material_id: int,
    qty,
    doc_type: str,
    doc_id: Optional[int],
    doc_no: Optional[str],
    user_id: Optional[int],
    remark: Optional[str] = None,
    biz_type: str = "out_assemble",
    purchase_contract_id: Optional[int] = None,
    supply_contract_id: Optional[int] = None,
    asset_ids: Optional[Sequence[int]] = None,
) -> tuple[list[models.InventoryAsset], Decimal]:
    """一物一码耗用的**唯一收口**：逐件取码 + 统一出库动作（扣码 + 写流水，同事务）。

    B5-24 方案 C′：一物一码的库存真源是 `inventory_assets`，不再维护数量余额；
    本函数通过 `inventory_actions.stock_out()` 完成出库（资产置 `consumed` + 事件流水），
    不再出现「扣码不扣余额」或「扣余额不扣码」的半边写。

    Args:
        qty: 耗用数量（必须为整数件）。
        biz_type: 流水业务类型（组装 ``out_assemble``）。
        doc_type / doc_id / doc_no: 流水回溯单据的三元组，与 `_write_move` 同口径。

    Returns:
        ``(按 FIFO/指定取出的资产列表, 本次耗用金额)`` —— 金额 = Σ 码面单位成本。
    """
    need = _q4(qty)
    if need <= 0:
        raise InvalidError("耗用数量必须大于 0")
    if need != int(need):
        raise InvalidError(f"一物一码物料只能整件耗用（当前 {need:g}）")
    wh = await db.get(models.Warehouse, int(warehouse_id))
    if wh is None:
        raise NotFoundError(f"仓库不存在（id={warehouse_id}）")
    picked = await asset_service.pick_assets_fifo(
        db, material_id=int(material_id), warehouse_id=int(warehouse_id), qty=need,
        asset_ids=asset_ids,
    )
    res = await stock_out(
        db, warehouse=wh, location_id=None, material_id=int(material_id), qty=need,
        biz_type=biz_type, doc_type=doc_type, doc_id=doc_id, doc_no=doc_no,
        user_id=user_id, remark=remark, assets=picked,
        asset_attrs={"status": ASSET_CONSUMED},
        purchase_contract_id=purchase_contract_id, supply_contract_id=supply_contract_id,
    )
    return list(picked), res.amount


async def _warehouse(db: AsyncSession, wid: int, field: str) -> models.Warehouse:
    wh = await db.get(models.Warehouse, wid) if wid else None
    if wh is None:
        raise InvalidError(f"{field}不存在（id={wid}）")
    if not wh.is_active:
        raise InvalidError(f"{field}「{wh.name}」已停用")
    return wh


def _assert_movement_rule(movement_type: str, fw: models.Warehouse, tw: models.Warehouse) -> None:
    """v4 §2.2 / §3.4：同所有者 = 调拨；跨所有者 = 采购/供货/移交。"""
    if movement_type not in models.MOVEMENT_TYPES:
        raise InvalidError(f"未知移动类型：{movement_type}")
    if fw.id == tw.id:
        raise InvalidError("源仓与目的仓不能相同")
    if movement_type == "transfer":
        if fw.owner_type != models.OWNER_SELF or tw.owner_type != models.OWNER_SELF:
            raise InvalidError("调拨只允许我方仓 → 我方仓；跨所有者请走采购 / 供货 / 移交")
        return
    if movement_type == "procurement":
        if fw.owner_type != "supplier":
            raise InvalidError("采购移动的源仓必须是供应商仓")
        if tw.owner_type not in ("self", "customer"):
            raise InvalidError("采购移动的目的仓必须是我方仓或客户仓")
        return
    if movement_type == "delivery":
        if fw.owner_type != models.OWNER_SELF:
            raise InvalidError("供货移交的源仓必须是我方仓")
        if tw.owner_type != "customer":
            raise InvalidError("供货移交的目的仓必须是客户仓")
        return
    raise InvalidError(f"未知移动类型：{movement_type}")


async def create_movement(
    db: AsyncSession,
    *,
    movement_type: str,
    mode: str,
    from_warehouse_id: int,
    to_warehouse_id: int,
    items: Sequence[dict],
    user_id: Optional[int],
    order_no: Optional[str] = None,
    source_type: Optional[str] = None,
    source_id: Optional[int] = None,
    source_no: Optional[str] = None,
    remark: Optional[str] = None,
    item_serials: Optional[dict[int, Sequence[str]]] = None,
    item_assets: Optional[dict[int, Sequence[models.InventoryAsset]]] = None,
) -> models.WhTransferOrder:
    """创建移动单。

    - ``mode='one_step'``：**同一事务**写出库 + 入库，状态 ``posted``；
    - ``mode='two_step'``：只建 ``draft``，后续 ``ship_movement`` / ``receive_movement``。

    items 每项：``material_id`` / ``qty`` / 可选 ``from_location_id`` / ``to_location_id`` /
    ``unit_cost``（不传则源仓移动加权平均；供应商仓必须传，否则成本为 0）。

    ``item_serials``：``{row_no: [序列号, ...]}``，供应商给的**厂商序列号**，按 ``row_no``
    对应明细（items 顺序即 row_no 1..N）。只用于建码时写入 ``InventoryAsset.vendor_serial``
    —— **不落移动单明细、不新增列**：序列号的真源仍是来源单据（如
    ``purchase_arrivals.serial_numbers``），移动单只是过账载体，再存一份就是第三套真源。
    """
    order, objs, fw, tw = await _build_order(
        db, movement_type=movement_type, mode=mode,
        from_warehouse_id=from_warehouse_id, to_warehouse_id=to_warehouse_id,
        items=items, user_id=user_id, order_no=order_no,
        source_type=source_type, source_id=source_id, source_no=source_no, remark=remark,
    )
    if mode == "one_step":
        await _post_one_step(db, order, objs, fw, tw, user_id, item_serials, item_assets)
    return order


async def _build_order(
    db: AsyncSession,
    *,
    movement_type: str,
    mode: str,
    from_warehouse_id: int,
    to_warehouse_id: int,
    items: Sequence[dict],
    user_id: Optional[int],
    order_no: Optional[str] = None,
    source_type: Optional[str] = None,
    source_id: Optional[int] = None,
    source_no: Optional[str] = None,
    remark: Optional[str] = None,
):
    """建单头 + 明细（**不**过账）。返回 ``(order, items, from_wh, to_wh)``。

    从 `create_movement` 抽出：套装移交需要「先建单 → 递归耗用+产出 → 再过 delivery」，
    单头必须先存在（组装流水要挂 `doc_id/doc_no` 追溯）。
    """
    if mode not in models.MOVEMENT_MODES:
        raise InvalidError(f"未知移动模式：{mode}")
    if not items:
        raise InvalidError("移动单至少需要一条明细")
    if mode == "two_step" and movement_type != "transfer":
        raise InvalidError("只有仓库调拨支持两步移动；采购/供货/移交都是一步")
    if mode == "one_step" and movement_type == "transfer":
        raise InvalidError("仓库调拨必须两步：发出 → 接收")
    fw = await _warehouse(db, from_warehouse_id, "源仓")
    tw = await _warehouse(db, to_warehouse_id, "目的仓")
    _assert_movement_rule(movement_type, fw, tw)

    if order_no is None:
        from .numbering_alloc import allocate_no
        # §7.2 建议统一前缀 WM，但 WM 尚未注册编号模板；批 1 先复用既有 WT，
        # 避免在本批引入模板/权限/迁移三条额外变更（实施细节，已在报告标注）。
        order_no = await allocate_no(db, "WT")

    order = models.WhTransferOrder(
        order_no=order_no,
        from_warehouse_id=fw.id, to_warehouse_id=tw.id,
        movement_type=movement_type, mode=mode,
        source_type=source_type, source_id=source_id, source_no=source_no,
        status=TRANSFER_DRAFT, total_qty=_ZERO, total_amount=_ZERO,
        created_by=user_id, remark=remark,
    )
    db.add(order)
    await db.flush()

    objs = []
    for idx, row in enumerate(items, start=1):
        qty = _q4(row.get("qty"))
        if qty <= 0:
            raise InvalidError("移动数量必须大于 0")
        objs.append(models.WhTransferItem(
            order_id=order.id, row_no=idx, material_id=int(row["material_id"]),
            from_location_id=row.get("from_location_id"), to_location_id=row.get("to_location_id"),
            qty=qty, unit_cost=_q6(row.get("unit_cost") or 0), amount=_ZERO,
            remark=row.get("remark"),
        ))
    db.add_all(objs)
    await db.flush()
    order.total_qty = _q4(sum((_d(i.qty) for i in objs), _ZERO))
    return order, objs, fw, tw


async def _source_contract_refs(
    db: AsyncSession, order: models.WhTransferOrder
) -> tuple[Optional[int], Optional[int], Optional[int]]:
    """来源的 (采购合同, 供货合同, 客户)。备库存货后两者为空 —— 不猜。"""
    pc_id, sc_id = await contracts_of_source(db, order)
    customer_id = None
    if sc_id:
        sc = await db.get(models.SupplyContract, int(sc_id))
        customer_id = sc.customer_id if sc is not None else None
    return pc_id, sc_id, customer_id


def _procurement_new_assets(*, order, it, tw, is_serial, item_serials, refs):
    """采购入库建码参数（v7：建码只写采购合同；供货合同/客户由供货到货再绑定）。

    目标仓 = 自有仓 → 正常建码；目标仓 = 客户仓（直供）且一物一码 → 建码为「已交付」
    （一物一码真源是资产台账，不再维护客户仓数量余额）。其余返回 None。
    """
    if order.movement_type != "procurement":
        return None
    pc_id, sc_id, sc_customer_id = refs
    if tw.owner_type == models.OWNER_SELF:
        return NewAssets(
            vendor_serials=(item_serials or {}).get(int(it.row_no)),
            purchase_contract_id=pc_id,
        )
    if is_serial:
        return NewAssets(
            purchase_contract_id=pc_id, supply_contract_id=sc_id,
            customer_id=sc_customer_id or tw.owner_customer_id,
            status=ASSET_DELIVERED,
        )
    return None


async def _post_one_step(
    db: AsyncSession,
    order: models.WhTransferOrder,
    items: Sequence[models.WhTransferItem],
    fw: models.Warehouse,
    tw: models.Warehouse,
    user_id: Optional[int],
    item_serials: Optional[dict[int, Sequence[str]]] = None,
    item_assets: Optional[dict[int, Sequence[models.InventoryAsset]]] = None,
) -> None:
    """一步移动过账：逐行 出(源仓) + 入(目的仓)，两腿都走统一入库/出库动作。"""
    await ensure_balance_rows(
        db, fw.id, [(i.material_id, i.from_location_id) for i in items]
    )
    await ensure_balance_rows(
        db, tw.id, [(i.material_id, i.to_location_id) for i in items]
    )
    # 同物料多行时不重复锁；源仓 / 目的仓合并按 (warehouse_id, material_id, location_id) 全局排序加锁，防死锁。
    await lock_balances_sorted(
        db,
        [(fw.id, int(i.material_id), i.from_location_id) for i in items]
        + [(tw.id, int(i.material_id), i.to_location_id) for i in items],
    )
    serial_ids = await asset_service.serial_material_ids(db, {int(i.material_id) for i in items})
    refs = await _source_contract_refs(db, order)
    for it in items:
        is_serial = int(it.material_id) in serial_ids
        await _post_one_step_line(
            db, order=order, it=it, fw=fw, tw=tw, user_id=user_id,
            picked=list((item_assets or {}).get(int(it.row_no)) or ()), refs=refs,
            new_assets=_procurement_new_assets(
                order=order, it=it, tw=tw, is_serial=is_serial,
                item_serials=item_serials, refs=refs,
            ),
        )
    order.total_amount = _q2(sum((_d(i.amount) for i in items), _ZERO))
    order.status = TRANSFER_POSTED
    order.shipped_by = user_id
    order.shipped_at = _now()
    order.received_by = user_id
    order.received_at = _now()
    await db.flush()


async def _post_one_step_line(
    db: AsyncSession, *, order, it, fw, tw, user_id, picked, refs, new_assets,
) -> None:
    """一步移动的单行：先出源仓、再入目的仓（两腿都是统一动作）。"""
    qty = _q4(it.qty)
    mid = int(it.material_id)
    _pc_id, sc_id, sc_customer_id = refs
    is_delivery = order.movement_type == "delivery"
    biz_out = "out_purchase" if order.movement_type == "procurement" else "out_sale"
    biz_in = "in_purchase" if order.movement_type == "procurement" else "in_sale"
    out_attrs = None
    if picked:
        out_attrs = {
            "status": ASSET_DELIVERED, "warehouse_id": int(tw.id),
            "location_id": it.to_location_id, "customer_id": sc_customer_id,
            "contract_id": sc_id, "outbound_at": _now(),
        }
        if order.source_type == "transfer_record" and order.source_id:
            out_attrs.update(outbound_doc_type="transfer_record",
                             outbound_doc_id=int(order.source_id))
        else:
            out_attrs.update(outbound_doc_type="movement", outbound_doc_id=int(order.id))
    res_out = await stock_out(
        db, warehouse=fw, location_id=it.from_location_id, material_id=mid, qty=qty,
        biz_type=biz_out, doc_type="movement", doc_id=order.id, doc_no=order.order_no,
        doc_item_id=it.id, user_id=user_id,
        remark=f"移动单 {order.order_no} 出库（{order.movement_type}）",
        unit_cost=_q6(it.unit_cost) if fw.owner_type == "supplier" else None,
        allow_negative=(fw.owner_type == "supplier"),
        assets=picked or None, asset_attrs=out_attrs,
    )
    if fw.owner_type != "supplier":
        it.unit_cost = res_out.unit_cost
    it.amount = res_out.amount
    in_attrs = ({"status": ASSET_DELIVERED, "warehouse_id": int(tw.id),
                 "location_id": it.to_location_id} if (is_delivery and picked) else None)
    doc_link = None
    if is_delivery and picked and order.source_type == "transfer_record" and order.source_id:
        # 资产↔移交单关联（交付档案：资产详情「单据链接」按此显示）
        doc_link = ("transfer_record", int(order.source_id), None, DOC_ASSET_DELIVER)
    await stock_in(
        db, warehouse=tw, location_id=it.to_location_id, material_id=mid, qty=qty,
        amount=res_out.amount, unit_cost=res_out.unit_cost,
        biz_type=biz_in, doc_type="movement", doc_id=order.id, doc_no=order.order_no,
        doc_item_id=it.id, user_id=user_id,
        remark=f"移动单 {order.order_no} 入库（{order.movement_type}）",
        new_assets=new_assets,
        assets=picked if (is_delivery and picked) else None,
        asset_attrs=in_attrs, doc_link=doc_link,
    )


async def _assert_location_scope(
    db: AsyncSession, wh: models.Warehouse, pairs
) -> None:
    """校验库位用法：未启用库位的仓库不得填 location_id；已填的必须属于该仓且在启用状态。

    `pairs` = (warehouse_id, location_id) 序列。从 router 迁入（R-0310）：
    两版调拨实现合并后这里必须校验，否则 route 层删掉重复实现就丢了这道门。
    """
    loc_ids = {int(lid) for _wid, lid in pairs if lid}
    if not loc_ids:
        return
    rows = (await db.execute(
        select(models.WarehouseLocation).where(models.WarehouseLocation.id.in_(loc_ids))
    )).scalars().all()
    by_id = {int(loc.id): loc for loc in rows}
    for wid, lid in pairs:
        if not lid:
            continue
        loc = by_id.get(int(lid))
        if loc is None or int(loc.warehouse_id) != int(wid):
            raise InvalidError(f"库位不属于该仓库：warehouse_id={wid} location_id={lid}")
        if not loc.is_active:
            raise InvalidError(f"库位已停用：{loc.name}")


async def ship_movement(
    db: AsyncSession, movement_id: int, user_id: Optional[int]
) -> models.WhTransferOrder:
    """两步移动：发出（源仓出，进入在途）。"""
    order = await db.get(models.WhTransferOrder, movement_id, with_for_update=True)
    if order is None:
        raise NotFoundError("调拨单不存在")
    if order.status != TRANSFER_DRAFT:
        raise InvalidError(f"当前状态（{order.status}）不能发出")
    if order.mode != "two_step" or order.movement_type != "transfer":
        raise InvalidError("只有两步仓库调拨可以发出")
    fw = await _warehouse(db, order.from_warehouse_id, "源仓")
    items = (await db.execute(
        select(models.WhTransferItem).where(models.WhTransferItem.order_id == order.id)
        .order_by(models.WhTransferItem.row_no, models.WhTransferItem.id)
    )).scalars().all()
    if not items:
        raise InvalidError("调拨明细为空")
    await _assert_location_scope(db, fw, [(fw.id, i.from_location_id) for i in items])
    await ensure_balance_rows(db, fw.id, [(i.material_id, i.from_location_id) for i in items])
    # M3：按 key 排序预锁，避免并发交叉单按 row_no 顺序加锁死锁
    await lock_balances_sorted(
        db, [(fw.id, int(i.material_id), i.from_location_id) for i in items]
    )
    serial_ids = await asset_service.serial_material_ids(db, {int(i.material_id) for i in items})
    for it in items:
        await _ship_item(db, order=order, it=it, fw=fw, user_id=user_id,
                         is_serial=int(it.material_id) in serial_ids)
    order.total_amount = _q2(sum((_d(i.amount) for i in items), _ZERO))
    order.status = TRANSFER_SHIPPED
    order.shipped_by = user_id
    order.shipped_at = _now()
    await db.flush()
    return order


async def _ship_item(db, *, order, it, fw, user_id, is_serial) -> None:
    """调拨发出单行：源仓出库（一物一码 FIFO 取件、置在途、挂单据关联）。"""
    qty = _q4(it.qty)
    picked = []
    if is_serial:
        # R-0291 P3：发出即在途 —— 资产必须离开 in_stock，否则第二张单还能把它再选一次。
        picked = await asset_service.pick_assets_fifo(
            db, material_id=int(it.material_id), warehouse_id=int(fw.id), qty=qty,
        )
    res = await stock_out(
        db, warehouse=fw, location_id=it.from_location_id, material_id=int(it.material_id),
        qty=qty, biz_type="transfer_out", doc_type="movement", doc_id=order.id,
        doc_no=order.order_no, doc_item_id=it.id, user_id=user_id,
        remark=f"移动单 {order.order_no} 发出",
        assets=picked or None,
        asset_attrs={"status": ASSET_IN_TRANSIT} if picked else None,
        # 资产↔调拨单关联沿用 doc_type="transfer"（接收端按它回查在途件）
        doc_link=("transfer", int(order.id), int(it.id), DOC_ASSET_DELIVER) if picked else None,
    )
    it.unit_cost = res.unit_cost
    it.amount = res.amount


async def receive_movement(
    db: AsyncSession, movement_id: int, user_id: Optional[int]
) -> models.WhTransferOrder:
    """两步移动：接收（目的仓入，按发出锁定的成本）。"""
    order = await db.get(models.WhTransferOrder, movement_id, with_for_update=True)
    if order is None:
        raise NotFoundError("调拨单不存在")
    if order.status != TRANSFER_SHIPPED:
        raise InvalidError(f"当前状态（{order.status}）不能接收")
    tw = await _warehouse(db, order.to_warehouse_id, "目的仓")
    items = (await db.execute(
        select(models.WhTransferItem).where(models.WhTransferItem.order_id == order.id)
        .order_by(models.WhTransferItem.row_no, models.WhTransferItem.id)
    )).scalars().all()
    if not items:
        raise InvalidError("调拨明细为空")
    await _assert_location_scope(db, tw, [(tw.id, i.to_location_id) for i in items])
    await ensure_balance_rows(db, tw.id, [(i.material_id, i.to_location_id) for i in items])
    # M3：按 key 排序预锁，避免并发交叉单按 row_no 顺序加锁死锁
    await lock_balances_sorted(
        db, [(tw.id, int(i.material_id), i.to_location_id) for i in items]
    )
    serial_ids = await asset_service.serial_material_ids(db, {int(i.material_id) for i in items})
    for it in items:
        picked = await _transit_assets_of_item(db, order, it) if int(it.material_id) in serial_ids else []
        await stock_in(
            db, warehouse=tw, location_id=it.to_location_id, material_id=int(it.material_id),
            qty=_q4(it.qty), amount=_q2(it.amount), unit_cost=_q6(it.unit_cost),
            biz_type="transfer_in", doc_type="movement", doc_id=order.id,
            doc_no=order.order_no, doc_item_id=it.id, user_id=user_id,
            remark=f"移动单 {order.order_no} 接收",
            assets=picked or None,
            asset_attrs=({"status": ASSET_IN_STOCK, "warehouse_id": int(tw.id),
                          "location_id": it.to_location_id} if picked else None),
        )
    order.status = TRANSFER_RECEIVED
    order.received_by = user_id
    order.received_at = _now()
    await db.flush()
    return order


async def _transit_assets_of_item(db, order, it):
    """接收端回查本次调拨该行的在途资产（件数不符即拒绝，防错收）。"""
    qty = _q4(it.qty)
    picked = list((await db.execute(
        select(models.InventoryAsset)
        .join(models.WhDocAsset, models.WhDocAsset.asset_id == models.InventoryAsset.id)
        .where(
            models.WhDocAsset.doc_type == "transfer",
            models.WhDocAsset.doc_id == order.id,
            models.WhDocAsset.doc_item_id == it.id,
            models.InventoryAsset.status == ASSET_IN_TRANSIT,
        )
    )).scalars().all())
    if len(picked) != int(qty):
        raise ConflictError(f"在途资产件数（{len(picked)}）与调拨数量（{int(qty)}）不一致，不能接收；请先对账")
    return picked


# ============================== 业务单据挂接 ==============================
async def link_source(
    db: AsyncSession,
    movement: models.WhTransferOrder,
    source_type: str,
    source_id: Optional[int],
    source_no: Optional[str] = None,
) -> None:
    """把业务单据挂到移动单；同一业务单据只能挂一张（`(source_type, source_id)` 唯一）。"""
    if not source_id:
        return
    hit = await db.scalar(
        select(models.WhMovementLink).where(
            models.WhMovementLink.source_type == source_type,
            models.WhMovementLink.source_id == int(source_id),
        )
    )
    if hit is not None:
        if int(hit.movement_id) != int(movement.id):
            raise InvalidError("该业务单据已挂到另一张移动单")
        return
    db.add(models.WhMovementLink(
        movement_id=movement.id, source_type=source_type,
        source_id=int(source_id), source_no=source_no,
    ))
    await db.flush()


async def movement_of_source(
    db: AsyncSession, source_type: str, source_id: Optional[int]
) -> Optional[models.WhTransferOrder]:
    if not source_id:
        return None
    return await db.scalar(
        select(models.WhTransferOrder)
        .join(models.WhMovementLink, models.WhMovementLink.movement_id == models.WhTransferOrder.id)
        .where(
            models.WhMovementLink.source_type == source_type,
            models.WhMovementLink.source_id == int(source_id),
            models.WhTransferOrder.status != TRANSFER_VOID,
        )
        .order_by(models.WhTransferOrder.id.desc())
        .limit(1)
    )


async def _source_voided(db: AsyncSession, source_type: str, source_id: int) -> bool:
    model = {
        "purchase_arrival": models.PurchaseArrival,
        "supply_arrival": models.SupplyShipment,
        "transfer_record": models.TransferRecord,
    }.get(source_type)
    if model is None:
        return False
    obj = await db.get(model, int(source_id))
    return obj is None or getattr(obj, "voided_at", None) is not None


async def _reverse_movement(
    db: AsyncSession,
    mv: models.WhTransferOrder,
    user_id: Optional[int],
    reason: Optional[str],
    *,
    source_type: Optional[str] = None,
    source_id: Optional[int] = None,
) -> None:
    """冲销一张已过账的一步移动（源仓加回、目的仓扣回）—— 两腿都是统一入库/出库动作。

    注：2026-12-03 起供货移交不再现场组装（套装成品必须先由「仓库 → 组装」产出），
    本函数不再处理「移动单内的 out_assemble / in_assemble 流水」—— 该旧分支已随
    现场组装路径一并删除。
    """
    if mv.status == TRANSFER_VOID:
        return
    if mv.mode == "two_step":
        if mv.status != TRANSFER_DRAFT:
            raise InvalidError("该调拨已发出/已接收，不能作废；请创建反向调拨单")
        mv.status = TRANSFER_VOID
        mv.voided_at = _now()
        mv.void_reason = (reason or "源单作废")[:500]
        return

    items = (await db.execute(
        select(models.WhTransferItem).where(models.WhTransferItem.order_id == mv.id)
        .order_by(models.WhTransferItem.row_no, models.WhTransferItem.id)
    )).scalars().all()
    if not items:
        mv.status = TRANSFER_VOID
        mv.voided_at = _now()
        mv.void_reason = (reason or "源单作废")[:500]
        return

    fw = await db.get(models.Warehouse, int(mv.from_warehouse_id))
    tw = await db.get(models.Warehouse, int(mv.to_warehouse_id))
    if fw is None or tw is None:
        raise NotFoundError("移动单的源仓/目的仓不存在，无法作废")
    await ensure_balance_rows(db, mv.from_warehouse_id, [(i.material_id, i.from_location_id) for i in items])
    await ensure_balance_rows(db, mv.to_warehouse_id, [(i.material_id, i.to_location_id) for i in items])
    # M3：源仓 + 目的仓合并按 key 排序预锁，防并发交叉单死锁
    await lock_balances_sorted(
        db,
        [(mv.from_warehouse_id, int(i.material_id), i.from_location_id) for i in items]
        + [(mv.to_warehouse_id, int(i.material_id), i.to_location_id) for i in items],
    )
    serial_ids = await asset_service.serial_material_ids(db, {int(i.material_id) for i in items})
    for it in items:
        await _reverse_item(db, mv=mv, it=it, fw=fw, tw=tw, user_id=user_id, reason=reason,
                            is_serial=int(it.material_id) in serial_ids)
    mv.status = TRANSFER_VOID
    mv.voided_at = _now()
    mv.void_reason = (reason or "源单作废")[:500]
    await db.flush()


async def _reverse_item(db, *, mv, it, fw, tw, user_id, reason, is_serial) -> None:
    """冲销单行：源仓加回（入）+ 目的仓扣回（出）；一物一码同行动台。"""
    qty, amount = _q4(it.qty), _q2(it.amount)
    doc_type = "transfer" if mv.movement_type == "transfer" else "movement"
    picked = ((await asset_service.assets_of_doc_item(db, doc_type, mv.id, int(it.id)))
              if is_serial else [])
    src_attrs = None
    if is_serial and mv.movement_type == "transfer":
        src_attrs = {"status": ASSET_IN_STOCK, "warehouse_id": int(fw.id),
                     "location_id": it.from_location_id}
    await stock_in(
        db, warehouse=fw, location_id=it.from_location_id, material_id=int(it.material_id),
        qty=qty, amount=amount, unit_cost=_q6(it.unit_cost), biz_type="inbound_void",
        doc_type="movement", doc_id=mv.id, doc_no=mv.order_no, doc_item_id=it.id,
        user_id=user_id, remark=f"移动单 {mv.order_no} 作废冲销（源仓加回）",
        assets=picked if src_attrs else None, asset_attrs=src_attrs,
    )
    out_attrs, note, actual = None, None, amount
    if is_serial and mv.movement_type == "procurement" and picked:
        # 来货被作废：实物随退货离开，资产终态 scrapped（不物理删，码可能已贴到设备上）
        out_attrs = {"status": ASSET_SCRAPPED}
        note = f"源单作废：{(reason or '')[:100]}"
    if not is_serial:
        tgt_bal = await lock_balance(db, int(tw.id), int(it.material_id), it.to_location_id)
        tq = _q4(_d(tgt_bal.qty) - qty)
        if tq < 0:
            raise InvalidError("目的仓的货已流转，无法作废；请先用反向移动冲抵（货已不在原目的仓）")
        # M1：目的仓金额可能已不足全额冲销（零成本入库摊薄均价后货又被出走）。
        # 余额只能减到 0，流水也按「实际可冲金额」记，否则 Σ流水金额 ≠ 余额金额。
        actual = _q2(max(_ZERO, min(amount, _d(tgt_bal.amount))))
    await stock_out(
        db, warehouse=tw, location_id=it.to_location_id, material_id=int(it.material_id),
        qty=qty, amount=actual, unit_cost=_q6(it.unit_cost), biz_type="outbound_void",
        doc_type="movement", doc_id=mv.id, doc_no=mv.order_no, doc_item_id=it.id,
        user_id=user_id, remark=f"移动单 {mv.order_no} 作废冲销（目的仓扣回）",
        assets=picked if out_attrs else None, asset_attrs=out_attrs, remark_append=note,
    )
    gap = _q2(amount - actual) if not is_serial else _ZERO
    if gap > 0:
        # 差额单独写一条零值调整流水留痕，不破坏 Σ流水 = 余额 的恒等式
        await stock_adjust(
            db, warehouse=tw, location_id=it.to_location_id, material_id=int(it.material_id),
            qty_delta=_ZERO, amount_delta=_ZERO, biz_type="outbound_void",
            doc_type="movement", doc_id=mv.id, doc_no=mv.order_no, doc_item_id=it.id,
            user_id=user_id, unit_cost=_ZERO,
            remark=(f"移动单 {mv.order_no} 作废冲销金额调整：应冲 {amount}，"
                    f"实际仅可冲 {actual}，差额 {gap} 已在此前出库成本中消化"),
        )


async def void_movement_of_source(
    db: AsyncSession,
    source_type: str,
    source_id: Optional[int],
    user_id: Optional[int],
    reason: Optional[str] = None,
) -> Optional[models.WhTransferOrder]:
    """源单作废时冲销它挂的移动单（共享移动单上还有其它活单据 → 400）。"""
    mv = await movement_of_source(db, source_type, source_id)
    if mv is None:
        return None
    others = (await db.execute(
        select(models.WhMovementLink).where(
            models.WhMovementLink.movement_id == mv.id,
            ~(
                (models.WhMovementLink.source_type == source_type)
                & (models.WhMovementLink.source_id == int(source_id or 0))
            ),
        )
    )).scalars().all()
    for other in others:
        if not await _source_voided(db, other.source_type, other.source_id):
            raise InvalidError("该移动单还挂着其它未作废的业务单据（采购到货与供货到货共享同一实收），" "请先作废对方单据再撤销")
    await _reverse_movement(
        db, mv, user_id, reason, source_type=source_type, source_id=source_id
    )
    return mv
