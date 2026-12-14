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
from typing import Iterable, Optional, Sequence, Any

from .domain_errors import ConflictError, DomainError, InvalidError, NotFoundError
from sqlalchemy import delete, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from . import models
from .constants import (
    ASSET_CONSUMED, ASSET_IN_STOCK, ASSET_IN_TRANSIT, ASSET_SCRAPPED,
    TRANSFER_DRAFT, TRANSFER_POSTED, TRANSFER_RECEIVED, TRANSFER_SHIPPED, TRANSFER_VOID,
)
from . import asset_service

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


# ============================== 库存核心（与 routers/warehouse.py 同口径） ==============================
async def ensure_balance_rows(
    db: AsyncSession, warehouse_id: int, keys: Iterable[tuple[int, Optional[int]]]
) -> None:
    for material_id, location_id in {(int(m), (int(l) if l else None)) for m, l in keys}:
        await db.execute(
            text(
                "INSERT INTO stock_balances "
                "(warehouse_id, location_id, material_id, qty, amount, updated_at) "
                "VALUES (:wid, :lid, :mid, 0, 0, now()) "
                "ON CONFLICT DO NOTHING"
            ),
            {"wid": warehouse_id, "lid": location_id, "mid": material_id},
        )


async def lock_balance(
    db: AsyncSession, warehouse_id: int, material_id: int, location_id: Optional[int]
) -> models.StockBalance:
    stmt = select(models.StockBalance).where(
        models.StockBalance.warehouse_id == warehouse_id,
        models.StockBalance.material_id == material_id,
    )
    stmt = stmt.where(
        models.StockBalance.location_id.is_(None)
        if location_id is None else models.StockBalance.location_id == location_id
    )
    bal = (await db.execute(stmt.with_for_update())).scalar_one_or_none()
    if bal is None:
        raise DomainError(f"库存行初始化失败：warehouse_id={warehouse_id} material_id={material_id} " f"location_id={location_id}（ensure_balance_rows 之后仍取不到，请检查唯一约束/库位）", 500)
    return bal


async def lock_balances_sorted(
    db: AsyncSession, keys: Iterable[tuple[int, int, Optional[int]]]
) -> None:
    """按 (warehouse_id, material_id, location_id) 全局排序后逐行 FOR UPDATE。

    并发下两张单据按各自 row_no 顺序锁同一批库存行会互相等待 ⇒ 死锁。
    所有写 `stock_balances` 的路径在 `ensure_balance_rows` 之后、逐行取余额之前
    统一先走这里预锁，保证跨事务加锁顺序一致（对照 `_post_one_step` 的原排序做法）。
    `location_id` 可能为 None，排序键用 (是否有值, 值) 规避 None/int 比较异常。
    """
    uniq = {(int(w), int(m), (int(l) if l else None)) for w, m, l in keys}
    ordered = sorted(uniq, key=lambda k: (k[0], k[1], k[2] is not None, k[2] or 0))
    for wid, mid, lid in ordered:
        await lock_balance(db, wid, mid, lid)


def apply_out_supplier(
    bal: models.StockBalance, qty: Decimal, unit_cost: Decimal
) -> tuple[Decimal, Decimal, Decimal]:
    """供应商仓出库：**允许负库存**，金额同样为负（采购发出量台账）。"""
    cur_qty = _d(bal.qty)
    cur_amount = _d(bal.amount)
    out_amount = _q2(qty * unit_cost)
    return out_amount, _q4(cur_qty - qty), _q2(cur_amount - out_amount)


def apply_out_normal(bal: models.StockBalance, qty: Decimal, label: str = "") -> tuple[Decimal, Decimal, Decimal]:
    """自有/客户仓出库：移动加权平均 + 清仓尾差归零 + 库存不足拒绝。"""
    cur_qty = _d(bal.qty)
    cur_amount = _d(bal.amount)
    if cur_qty <= 0 or cur_qty < qty:
        raise InvalidError(f"库存不足：{label or ('物料 id=' + str(bal.material_id))} 当前可用 {cur_qty}，本次需出 {qty}")
    if qty == cur_qty:
        return _q2(cur_amount), _ZERO, _ZERO
    out_amount = _q2(cur_amount / cur_qty * qty)
    new_qty = _q4(cur_qty - qty)
    new_amount = _q2(cur_amount - out_amount)
    if new_qty == 0:
        return _q2(cur_amount), _ZERO, _ZERO
    return out_amount, new_qty, new_amount


def apply_in(bal: models.StockBalance, qty: Decimal, amount: Decimal) -> tuple[Decimal, Decimal]:
    """入库后余额，返回 ``(new_qty, new_amount)``。

    入库是纯加法（不涉及计价/清仓尾差），所以这里只有两行 —— 但**必须是唯一实现**：
    `routers/warehouse.py` 的入库单过账也复用它，避免两处各写一遍 `_q4(bal.qty+qty)`。
    """
    return _q4(_d(bal.qty) + qty), _q2(_d(bal.amount) + amount)


def avg_cost(bal: models.StockBalance) -> Decimal:
    """余额均价 = 金额 / 数量（派生，不落库）。qty=0 时返回 0 —— 清仓时金额已被归零。"""
    q = _d(bal.qty)
    return _q6(_d(bal.amount) / q) if q else _ZERO


async def contracts_of_source(
    db: AsyncSession, order: models.WhTransferOrder,
) -> tuple[Optional[int], Optional[int]]:
    """从移动单的来源解析合同维度（R-0291 P3 / L1）。

    返回 `(purchase_contract_id, supply_contract_id)`；解析不到就给 None ——
    宁可为空，也不要按机型/物料猜一个合同（那会把流水记到别人的合同上）。
    """
    if not order.source_id:
        return None, None
    # R-0320：row 在三个分支分别是三种单据，同函数复用 ⇒ 标 Any
    row: Any = None
    if order.source_type == "purchase_arrival":
        row = await db.get(models.PurchaseArrival, int(order.source_id))
        if row is None:
            return None, None
        # 采购到货只是「采购合同」；**供货合同**要沿「采购下单 → 供货下单」这条外键链取
        # （`purchase_orders.supply_shipment_id`，v6 反推用的同一条链）。
        # 取不到就是「备库存货」——不要按物料/机型猜合同（会把流水记到别人的合同上）。
        sc_id = None
        if row.purchase_order_id:
            po = await db.get(models.PurchaseOrder, int(row.purchase_order_id))
            if po is not None and po.supply_shipment_id:
                ship = await db.get(models.SupplyShipment, int(po.supply_shipment_id))
                if ship is not None and ship.voided_at is None:
                    sc_id = int(ship.contract_id)
        return int(row.contract_id), sc_id
    if order.source_type == "supply_arrival":
        row = await db.get(models.SupplyShipment, int(order.source_id))
        return None, (int(row.contract_id) if row is not None else None)
    if order.source_type == "transfer_record":
        row = await db.get(models.TransferRecord, int(order.source_id))
        return None, (int(row.contract_id) if row is not None else None)
    return None, None


async def write_move_doc(
    db: AsyncSession,
    *,
    warehouse_id: int,
    location_id: Optional[int],
    material_id: int,
    biz_type: str,
    qty_delta: Decimal,
    amount_delta: Decimal,
    unit_cost: Decimal,
    balance_qty: Decimal,
    balance_amount: Decimal,
    user_id: Optional[int],
    doc_type: str,
    doc_id: Optional[int],
    doc_no: Optional[str] = None,
    doc_item_id: Optional[int] = None,
    entry_origin: str = "auto",
    purchase_contract_id: Optional[int] = None,
    supply_contract_id: Optional[int] = None,
    remark: Optional[str] = None,
) -> models.StockMove:
    """通用流水写入（R-0291 P4）：移动单、组装/拆解、手工单据共用。

    ⚠️ 收口成一个函数的原因：组装/拆解不是移动单，但流水的字段口径
    （余额快照、合同维度、来源标识）必须与移动单**逐字一致** —— 复制一份必然漂移。
    """
    mv = models.StockMove(
        warehouse_id=warehouse_id, location_id=location_id, material_id=material_id,
        biz_type=biz_type, qty_delta=qty_delta, amount_delta=amount_delta, unit_cost=unit_cost,
        balance_qty=balance_qty, balance_amount=balance_amount,
        doc_type=doc_type, doc_id=doc_id, doc_no=doc_no, doc_item_id=doc_item_id,
        operator_id=user_id, remark=remark, entry_origin=entry_origin,
        purchase_contract_id=purchase_contract_id, supply_contract_id=supply_contract_id,
    )
    db.add(mv)
    await db.flush()
    return mv


async def write_move(
    db: AsyncSession,
    *,
    warehouse_id: int,
    location_id: Optional[int],
    material_id: int,
    biz_type: str,
    qty_delta: Decimal,
    amount_delta: Decimal,
    unit_cost: Decimal,
    balance_qty: Decimal,
    balance_amount: Decimal,
    user_id: Optional[int],
    movement: models.WhTransferOrder,
    remark: Optional[str] = None,
) -> models.StockMove:
    pc, sc = await contracts_of_source(db, movement)
    return await write_move_doc(
        db, warehouse_id=warehouse_id, location_id=location_id, material_id=material_id,
        biz_type=biz_type, qty_delta=qty_delta, amount_delta=amount_delta, unit_cost=unit_cost,
        balance_qty=balance_qty, balance_amount=balance_amount, user_id=user_id,
        doc_type="movement", doc_id=movement.id, doc_no=movement.order_no,
        entry_origin="auto", purchase_contract_id=pc, supply_contract_id=sc, remark=remark,
    )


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
    """一物一码耗用的**唯一收口**：扣码 + 扣余额 + 写流水，三件事同事务对齐。

    为什么必须收口（2026-12-10，R-0291 回归）：一物一码的"数量"有两个记账面 ——
    ``stock_balances``（汇总口径，库存总览/可用量读它）与 ``inventory_assets``（逐件口径）。
    组装此前只把码置 ``consumed``、不动余额也不写流水 ⇒ 总览仍显示旧数、流水无行、
    出库/调拨的"可用量"虚高，账实不符只能靠盘点兜底（实测 WS-001 就是这样补回来的）。

    余额不足时**报错而不是硬扣**：余额与码数不一致本身就是账实问题，静默扣成负数
    只会让差异越滚越大（正确做法是先盘点/对账）。

    ⚠️ 本函数自己 ``ensure + lock`` 余额行；同一事务内对同一行二次加锁是安全的
    （行锁已由本事务持有），但仍建议调用方按 ``material_id`` 升序调用以免跨事务死锁。

    Args:
        qty: 耗用数量（必须为整数件）。
        biz_type: 流水业务类型（组装 ``out_assemble``；套装移交沿用同名口径）。
        doc_type / doc_id / doc_no: 流水回溯单据的三元组，与 ``write_move_doc`` 同口径。

    Returns:
        ``(按 FIFO 取出的资产列表, 本次耗用金额)`` —— 金额 = Σ 码面单位成本。
    """
    need = _q4(qty)
    if need <= 0:
        raise InvalidError("耗用数量必须大于 0")
    if need != int(need):
        raise InvalidError(f"一物一码物料只能整件耗用（当前 {need:g}）")

    mat = await db.get(models.Material, int(material_id))
    label = (mat.name if mat is not None else f"物料 #{material_id}")

    await ensure_balance_rows(db, int(warehouse_id), [(int(material_id), None)])
    bal = await lock_balance(db, int(warehouse_id), int(material_id), None)
    cur_qty = _d(bal.qty)
    if cur_qty < need:
        raise InvalidError(
            f"「{label}」余额与实物码不一致：余额 {cur_qty:g}，本次需 {need:g}。"
            f"请先盘点/对账后再操作（仓库 #{warehouse_id}）"
        )

    picked = await asset_service.pick_assets_fifo(
        db, material_id=int(material_id), warehouse_id=int(warehouse_id), qty=need,
        asset_ids=asset_ids,
    )
    out_amount = _q2(sum((Decimal(str(a.unit_cost)) for a in picked), _ZERO))
    new_qty = _q4(cur_qty - need)
    # 清仓（new_qty=0）时金额归零，与 apply_out_normal 同口径；金额为负说明历史漂移，
    # 同样归零 —— 负数余额金额会污染后续移动加权均价。
    new_amount = _ZERO if new_qty == 0 else _q2(_d(bal.amount) - out_amount)
    if new_amount < 0:
        new_amount = _ZERO

    for a in picked:
        a.status = ASSET_CONSUMED
    bal.qty, bal.amount = new_qty, new_amount

    unit = _q6(out_amount / need) if need else _ZERO
    await write_move_doc(
        db, warehouse_id=int(warehouse_id), location_id=None, material_id=int(material_id),
        biz_type=biz_type, qty_delta=-need, amount_delta=-out_amount,
        unit_cost=unit, balance_qty=new_qty, balance_amount=new_amount,
        user_id=user_id, doc_type=doc_type, doc_id=doc_id, doc_no=doc_no,
        purchase_contract_id=purchase_contract_id, supply_contract_id=supply_contract_id,
        remark=remark,
    )
    return list(picked), out_amount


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
        await _post_one_step(db, order, objs, fw, tw, user_id, item_serials)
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


async def _allocate_procurement_assets(
    db: AsyncSession,
    *,
    order: models.WhTransferOrder,
    item: models.WhTransferItem,
    tw: models.Warehouse,
    qty,
    unit_cost,
    item_serials,
    pc_id: Optional[int],
    sc_id: Optional[int],
    customer_id: Optional[int],
) -> None:
    """采购到货建码：写采购合同 + （合同货才有）供货合同与客户（2026-12-13）。

    v7（2026-12-14）：**建码只写采购合同**；供货合同/客户由供货到货（自动反推或从库存到货）
    再绑定 —— 绑定只由到货产生，避免“绑了合同但没到货”的码。`sc_id/customer_id` 仅保留
    形参兼容调用方，本函数不再写入资产。
    """
    await asset_service.allocate_assets_for_inbound(
        db, material_id=item.material_id, warehouse_id=tw.id,
        location_id=item.to_location_id, qty=qty, unit_cost=unit_cost,
        doc_type="movement", doc_id=order.id, doc_item_id=item.id,
        vendor_serials=(item_serials or {}).get(int(item.row_no)),
        purchase_contract_id=pc_id,
        supply_contract_id=None,
        customer_id=None,
    )


async def _post_one_step(
    db: AsyncSession,
    order: models.WhTransferOrder,
    items: Sequence[models.WhTransferItem],
    fw: models.Warehouse,
    tw: models.Warehouse,
    user_id: Optional[int],
    item_serials: Optional[dict[int, Sequence[str]]] = None,
) -> None:
    await ensure_balance_rows(
        db, fw.id, [(i.material_id, i.from_location_id) for i in items]
    )
    await ensure_balance_rows(
        db, tw.id, [(i.material_id, i.to_location_id) for i in items]
    )
    # 同物料多行时不重复锁（同一事务内二次 for update 会自锁等待）；
    # 源仓 / 目的仓合并按 (warehouse_id, material_id, location_id) 全局排序加锁，防并发死锁。
    await lock_balances_sorted(
        db,
        [(fw.id, int(i.material_id), i.from_location_id) for i in items]
        + [(tw.id, int(i.material_id), i.to_location_id) for i in items],
    )

    names = {
        int(m.id): m.name
        for m in (await db.execute(
            select(models.Material).where(
                models.Material.id.in_({int(i.material_id) for i in items})
            )
        )).scalars().all()
    }
    serial_ids = await asset_service.serial_material_ids(db, {int(i.material_id) for i in items})
    # 合同维度只解析一次：采购合同 + 供货合同 + 客户
    pc_id, sc_id, sc_customer_id = await _source_contract_refs(db, order)

    for it in items:
        qty = _q4(it.qty)
        bal = await lock_balance(db, fw.id, it.material_id, it.from_location_id)
        if fw.owner_type == "supplier":
            unit_cost = _q6(it.unit_cost) or _q6(avg_cost(bal))
            out_amount, new_qty, new_amount = apply_out_supplier(bal, qty, unit_cost)
        else:
            out_amount, new_qty, new_amount = apply_out_normal(
                bal, qty, names.get(int(it.material_id), "")
            )
            unit_cost = _q6(out_amount / qty) if qty else _ZERO
            it.unit_cost = unit_cost
        it.amount = out_amount
        bal.qty, bal.amount = new_qty, new_amount
        await write_move(
            db, warehouse_id=fw.id, location_id=it.from_location_id, material_id=it.material_id,
            biz_type="out_purchase" if order.movement_type == "procurement" else "out_sale",
            qty_delta=-qty, amount_delta=-out_amount, unit_cost=unit_cost,
            balance_qty=new_qty, balance_amount=new_amount,
            user_id=user_id, movement=order,
            remark=f"移动单 {order.order_no} 出库（{order.movement_type}）",
        )

        tgt = await lock_balance(db, tw.id, it.material_id, it.to_location_id)
        tq, ta = _q4(_d(tgt.qty) + qty), _q2(_d(tgt.amount) + out_amount)
        tgt.qty, tgt.amount = tq, ta
        await write_move(
            db, warehouse_id=tw.id, location_id=it.to_location_id, material_id=it.material_id,
            biz_type="in_purchase" if order.movement_type == "procurement" else "in_sale",
            qty_delta=qty, amount_delta=out_amount, unit_cost=unit_cost,
            balance_qty=tq, balance_amount=ta,
            user_id=user_id, movement=order,
            remark=f"移动单 {order.order_no} 入库（{order.movement_type}）",
        )
        # R-0291 P2：一物一码建码 —— **采购到货主路径在这里**，不经过入库单。
        #   只对自有仓建码（客户仓/供应商仓是台账，不是我的实物）；`item_serials` 按 row_no
        #   对应本行写进 vendor_serial（序列号不进码面，见 asset_code.py）。
        if order.movement_type == "procurement" and tw.owner_type == models.OWNER_SELF:
            await _allocate_procurement_assets(
                db, order=order, item=it, tw=tw, qty=qty, unit_cost=unit_cost,
                item_serials=item_serials, pc_id=pc_id, sc_id=sc_id,
                customer_id=sc_customer_id,
            )
        elif order.movement_type == "transfer" and int(it.material_id) in serial_ids:
            # R-0291 P3：一步式调拨的资产换仓（不建码，只换位置）。
            #   不换的话资产还挂在源仓、余额已到目的仓 ⇒ 对账必然不平。
            picked = await asset_service.pick_assets_fifo(
                db, material_id=it.material_id, warehouse_id=fw.id, qty=qty,
            )
            for a in picked:
                a.warehouse_id = tw.id
                a.location_id = it.to_location_id
            await asset_service.bind_doc_assets(
                db, doc_type="transfer", doc_id=order.id, doc_item_id=it.id,
                asset_ids=[int(a.id) for a in picked],
            )

    order.total_amount = _q2(sum((_d(i.amount) for i in items), _ZERO))
    order.status = TRANSFER_POSTED
    order.shipped_by = user_id
    order.shipped_at = _now()
    order.received_by = user_id
    order.received_at = _now()
    await db.flush()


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
    names = {
        int(m.id): m.name
        for m in (await db.execute(
            select(models.Material).where(
                models.Material.id.in_({int(i.material_id) for i in items})
            )
        )).scalars().all()
    }
    serial_ids = await asset_service.serial_material_ids(db, {int(i.material_id) for i in items})
    for it in items:
        qty = _q4(it.qty)
        bal = await lock_balance(db, fw.id, it.material_id, it.from_location_id)
        out_amount, new_qty, new_amount = apply_out_normal(bal, qty, names.get(int(it.material_id), ""))
        bal.qty, bal.amount = new_qty, new_amount
        it.unit_cost = _q6(out_amount / qty) if qty else _ZERO
        it.amount = out_amount
        await write_move(
            db, warehouse_id=fw.id, location_id=it.from_location_id, material_id=it.material_id,
            biz_type="transfer_out", qty_delta=-qty, amount_delta=-out_amount,
            unit_cost=it.unit_cost, balance_qty=new_qty, balance_amount=new_amount,
            user_id=user_id, movement=order, remark=f"移动单 {order.order_no} 发出",
        )
        if int(it.material_id) in serial_ids:
            # R-0291 P3：发出即在途 —— 资产必须离开 in_stock，否则第二张单还能把它再选一次。
            picked = await asset_service.pick_assets_fifo(
                db, material_id=it.material_id, warehouse_id=fw.id, qty=qty,
            )
            for a in picked:
                a.status = ASSET_IN_TRANSIT
            await asset_service.bind_doc_assets(
                db, doc_type="transfer", doc_id=order.id, doc_item_id=it.id,
                asset_ids=[int(a.id) for a in picked],
            )
    order.total_amount = _q2(sum((_d(i.amount) for i in items), _ZERO))
    order.status = TRANSFER_SHIPPED
    order.shipped_by = user_id
    order.shipped_at = _now()
    await db.flush()
    return order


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
    for it in items:
        qty = _q4(it.qty)
        amount = _q2(it.amount)
        bal = await lock_balance(db, tw.id, it.material_id, it.to_location_id)
        new_qty, new_amount = _q4(_d(bal.qty) + qty), _q2(_d(bal.amount) + amount)
        bal.qty, bal.amount = new_qty, new_amount
        await write_move(
            db, warehouse_id=tw.id, location_id=it.to_location_id, material_id=it.material_id,
            biz_type="transfer_in", qty_delta=qty, amount_delta=amount, unit_cost=_q6(it.unit_cost),
            balance_qty=new_qty, balance_amount=new_amount,
            user_id=user_id, movement=order, remark=f"移动单 {order.order_no} 接收",
        )
        picked = (await db.execute(
            select(models.InventoryAsset)
            .join(models.WhDocAsset, models.WhDocAsset.asset_id == models.InventoryAsset.id)
            .where(
                models.WhDocAsset.doc_type == "transfer",
                models.WhDocAsset.doc_id == order.id,
                models.WhDocAsset.doc_item_id == it.id,
                models.InventoryAsset.status == ASSET_IN_TRANSIT,
            )
        )).scalars().all()
        if picked:
            if len(picked) != int(qty):
                raise ConflictError(f"在途资产件数（{len(picked)}）与调拨数量（{int(qty)}）不一致，不能接收；请先对账")
            for a in picked:
                a.status = ASSET_IN_STOCK
                a.warehouse_id = tw.id
                a.location_id = it.to_location_id
    order.status = TRANSFER_RECEIVED
    order.received_by = user_id
    order.received_at = _now()
    await db.flush()
    return order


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
    """冲销一张已过账的一步移动（源仓加回、目的仓扣回）。"""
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

    await ensure_balance_rows(db, mv.from_warehouse_id, [(i.material_id, i.from_location_id) for i in items])
    await ensure_balance_rows(db, mv.to_warehouse_id, [(i.material_id, i.to_location_id) for i in items])
    # M3：源仓 + 目的仓合并按 key 排序预锁，防并发交叉单死锁
    await lock_balances_sorted(
        db,
        [(mv.from_warehouse_id, int(i.material_id), i.from_location_id) for i in items]
        + [(mv.to_warehouse_id, int(i.material_id), i.to_location_id) for i in items],
    )

    for it in items:
        qty = _q4(it.qty)
        amount = _q2(it.amount)
        src = await lock_balance(db, mv.from_warehouse_id, it.material_id, it.from_location_id)
        sq, sa = _q4(_d(src.qty) + qty), _q2(_d(src.amount) + amount)
        src.qty, src.amount = sq, sa
        await write_move(
            db, warehouse_id=mv.from_warehouse_id, location_id=it.from_location_id,
            material_id=it.material_id, biz_type="inbound_void",
            qty_delta=qty, amount_delta=amount, unit_cost=_q6(it.unit_cost),
            balance_qty=sq, balance_amount=sa, user_id=user_id, movement=mv,
            remark=f"移动单 {mv.order_no} 作废冲销（源仓加回）",
        )

        tgt = await lock_balance(db, mv.to_warehouse_id, it.material_id, it.to_location_id)
        tq = _q4(_d(tgt.qty) - qty)
        if tq < 0:
            raise InvalidError("目的仓的货已流转，无法作废；请先用反向移动冲抵（货已不在原目的仓）")
        # M1：目的仓金额可能已不足全额冲销（零成本入库摊薄均价后货又被出走）。
        # 余额只能减到 0，流水也必须按「实际可冲金额」记，否则 Σ流水金额 ≠ 余额金额
        # （reconcile ① 必报差异）。差额单独写一条零值调整流水留痕，不破坏恒等式。
        actual = _q2(max(_ZERO, min(amount, _d(tgt.amount))))
        ta = _q2(_d(tgt.amount) - actual)
        tgt.qty, tgt.amount = tq, ta
        await write_move(
            db, warehouse_id=mv.to_warehouse_id, location_id=it.to_location_id,
            material_id=it.material_id, biz_type="outbound_void",
            qty_delta=-qty, amount_delta=-actual, unit_cost=_q6(it.unit_cost),
            balance_qty=tq, balance_amount=ta, user_id=user_id, movement=mv,
            remark=f"移动单 {mv.order_no} 作废冲销（目的仓扣回）",
        )
        gap = _q2(amount - actual)
        if gap > 0:
            await write_move(
                db, warehouse_id=mv.to_warehouse_id, location_id=it.to_location_id,
                material_id=it.material_id, biz_type="outbound_void",
                qty_delta=_ZERO, amount_delta=_ZERO, unit_cost=_ZERO,
                balance_qty=tq, balance_amount=ta, user_id=user_id, movement=mv,
                remark=(
                    f"移动单 {mv.order_no} 作废冲销金额调整：应冲 {amount}，"
                    f"实际仅可冲 {actual}，差额 {gap} 已在此前出库成本中消化"
                ),
            )

    # R-0291 P3：资产回滚 —— 一步式移动被冲销后，实物状态必须跟着改。
    #   · procurement（来货被作废）：实物随退货离开，资产终态 scrapped。
    #     **不物理删**：码可能已经打印贴到设备上，删了历史追溯就断了。
    #   · transfer（换仓被冲销）：实物退回源仓，状态保持 in_stock。
    serial_ids = await asset_service.serial_material_ids(db, {int(i.material_id) for i in items})
    for it in items:
        if int(it.material_id) not in serial_ids:
            continue
        doc_type = "transfer" if mv.movement_type == "transfer" else "movement"
        picked = await asset_service.assets_of_doc_item(db, doc_type, mv.id, int(it.id))
        for a in picked:
            if mv.movement_type == "procurement":
                a.status = ASSET_SCRAPPED
                note = f"源单作废：{(reason or '')[:100]}"
                a.remark = f"{a.remark}｜{note}" if a.remark else note
            else:
                a.status = ASSET_IN_STOCK
                a.warehouse_id = mv.from_warehouse_id
                a.location_id = it.from_location_id

    # 套装移交作废：还要冲销「组装耗用 / 组装产出」两条流水。
    # 为什么必须做：上面的 delivery 冲销会把成品 A 加回源仓；若不冲掉 in_assemble，
    # 源仓就会留下"账上有、实物没有"的成品（组装件早已被客户签收/继续流转），
    # 而组件也不会回到仓库 —— 账实同时错两处。
    amoves = (await db.execute(
        select(models.StockMove).where(
            models.StockMove.doc_type == "movement",
            models.StockMove.doc_id == mv.id,
            models.StockMove.biz_type.in_(("out_assemble", "in_assemble")),
        ).order_by(models.StockMove.id)
    )).scalars().all()
    if amoves:
        # ① 扣回组装产出的成品（此时源仓 A 已被 delivery 冲销加回 qty）
        for amv in amoves:
            if amv.biz_type != "in_assemble":
                continue
            # in_assemble 的 qty_delta/amount_delta 本来就是正数 ⇒ 冲销就是原值取负
            void_q = _q4(amv.qty_delta)
            void_a = _q2(amv.amount_delta)
            bal = await lock_balance(db, mv.from_warehouse_id, amv.material_id, amv.location_id)
            nq = _q4(_d(bal.qty) - void_q)
            if nq < 0:
                raise InvalidError("成品库存已不足，无法作废该套装移交（货已进一步流转）；请先用反向业务冲抵")
            na = _q2(max(_ZERO, _d(bal.amount) - void_a))
            bal.qty, bal.amount = nq, na
            await write_move(
                db, warehouse_id=mv.from_warehouse_id, location_id=amv.location_id,
                material_id=amv.material_id, biz_type="outbound_void",
                qty_delta=-void_q, amount_delta=-void_a, unit_cost=_q6(amv.unit_cost),
                balance_qty=nq, balance_amount=na, user_id=user_id, movement=mv,
                remark=f"移动单 {mv.order_no} 作废冲销（组装产出扣回）",
            )
        # ② 把耗用的组件加回（按 material_id 排序，与过账加锁顺序一致）
        for amv in sorted((x for x in amoves if x.biz_type == "out_assemble"),
                        key=lambda x: int(x.material_id)):
            void_q = _q4(-_d(amv.qty_delta))
            void_a = _q2(-_d(amv.amount_delta))
            bal = await lock_balance(db, mv.from_warehouse_id, amv.material_id, amv.location_id)
            nq = _q4(_d(bal.qty) + void_q)
            na = _q2(_d(bal.amount) + void_a)
            bal.qty, bal.amount = nq, na
            await write_move(
                db, warehouse_id=mv.from_warehouse_id, location_id=amv.location_id,
                material_id=amv.material_id, biz_type="inbound_void",
                qty_delta=void_q, amount_delta=void_a, unit_cost=_q6(amv.unit_cost),
                balance_qty=nq, balance_amount=na, user_id=user_id, movement=mv,
                remark=f"移动单 {mv.order_no} 作废冲销（组装耗用退回）",
            )
        # 成品 A 归零后不留行（成品没有独立库存事实，留一行会被误当成"账上有成品"）
        for mid in {int(x.material_id) for x in amoves if x.biz_type == "in_assemble"}:
            await db.execute(
                delete(models.StockBalance).where(
                    models.StockBalance.warehouse_id == mv.from_warehouse_id,
                    models.StockBalance.material_id == mid,
                    models.StockBalance.location_id.is_(None),
                    models.StockBalance.qty == 0,
                    models.StockBalance.amount == 0,
                )
            )

    mv.status = TRANSFER_VOID
    mv.voided_at = _now()
    mv.void_reason = (reason or "源单作废")[:500]

    # P2d-1b2：匹配计数回退随 `supply_demand_matches` 一起删除 —— 库存/移动单本身的
    # 回退逻辑（上方余额、流水、组装耗用退回）不依赖匹配行，一字不动。
    await db.flush()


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

def set_balance(balance, new_qty, new_amount) -> None:
    """**唯一允许改余额值的地方**（R-0321）。

    为什么单独抽一个函数、而不是让各路由直接 `bal.qty = ...`：
    余额与流水必须成对出现 —— 「改了值但没写流水」会留下对账查不出来的孤儿状态
    （余额动了、流水说没动，或者反过来）。收成一个入口后，
    `tests/api/test_layer_boundaries.py` 可以按「routers 里有没有 `.qty, ... .amount =`」
    来守卫，而不是靠人记得。

    ⚠️ 它只赋值，**不写流水** —— 调用方必须紧接着写一条 `stock_moves`。
    这一点靠 review 与「余额↔流水」对账组兜底，不做成"一步完成"是因为
    各处的流水字段（合同维度、来源标识）差异很大，硬统一会逼出八套可选参数。

    调用方随后应调 `write_move_doc`（或 router 的 `_write_move`）。
    """
    balance.qty, balance.amount = new_qty, new_amount
