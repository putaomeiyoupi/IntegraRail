# -*- coding: utf-8 -*-
"""库存统一动作（B5-24 方案 C′）：**入库 / 出库** 是库内数量变化的仅有两个入口。

原则（`docs/PLAN_open_code_review_fixes_2026-12-27.md` §7.1.1）
--------------------------------------------------------------
1. **数据单真源** —— 一物一码（serial）物料的一切库存事实（有没有 / 在哪 / 什么状态 /
   属于谁）只认 `inventory_assets`；数量物料只认 `stock_balances` + `stock_moves`。
2. **动作原子化** —— 一次入库/出库的全部写入（余额、流水、资产状态/归属）在本模块内完成；
   本模块只 `flush`，事务边界归调用方（失败整体回滚）。
3. **出入库只此两条路** —— 不论业务原因（采购到货、销售出库、项目领用、现场装机确认、
   供货移交、客户退回、调拨、组装/拆解、盘点调整、期初……），对库来说都只是
   `stock_in()` 或 `stock_out()`；业务层不得直接改余额 / 流水 / 资产的 `status`·`warehouse_id`。

两种记账口径（同一个动作函数内分派）
------------------------------------
- **数量物料**：`ensure_balance_rows` + `lock_balance` → `apply_in` / `apply_out_*` → 写流水。
- **一物一码**：**不写 `stock_balances`**（真源是资产台账）；仍写一条 `stock_moves` 事件
  （`balance_qty` / `balance_amount` 取资产台账派生值，见 `asset_stock_snapshot`），并在
  同一动作内按调用方给出的 `assets` / `new_assets` / `asset_attrs` 变更资产台账。

守卫：`tests/api/test_inventory_actions_contract.py`（余额/流水/资产归属字段只允许在本模块写入）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Iterable, Optional, Sequence

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from . import asset_service, models
from .constants import (
    ASSET_DELIVERED,
    ASSET_IN_STOCK,
    ASSET_PENDING_INSPECTION,
)
from .domain_errors import DomainError, InvalidError

_ZERO = Decimal(0)
_Q2 = Decimal("0.01")
_Q4 = Decimal("0.0001")
_Q6 = Decimal("0.000001")

#: 视为「在仓」的资产状态 —— serial 的派生库存快照只数这三类。
#: 在途（还没到目的仓）/ 已耗用 / 报废 / 盘亏 / 拆解 都不算「在仓」。
SERIAL_STOCK_STATUSES: tuple[str, ...] = (
    ASSET_IN_STOCK, ASSET_PENDING_INSPECTION, ASSET_DELIVERED,
)

#: 统一动作允许写入资产台账的字段白名单（业务侧经 `asset_attrs` 只能传这些列）。
ASSET_ATTR_KEYS = frozenset({
    "status", "warehouse_id", "location_id", "customer_id", "contract_id",
    "allocated_supply_contract_id", "project_node_id", "parent_asset_id",
    "outbound_doc_type", "outbound_doc_id", "outbound_at", "unit_cost", "remark",
    # 交付确认（现场装机 → 客户仓）：与入库动作同事务写
    "delivery_confirmed_at", "delivery_confirmed_by", "delivery_note",
})

_UNSET = object()


# ============================== 数值 / 时间 ==============================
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


# ============================== 库存余额原语（唯一实现） ==============================
async def _non_serial_ids(db: AsyncSession, material_ids: set[int]) -> set[int]:
    """过滤出一物一码物料 id（B5-24：serial 不写 stock_balances，也不该铺零行）。"""
    if not material_ids:
        return set()
    rows = (await db.execute(
        select(models.Material.id).where(
            models.Material.id.in_(material_ids),
            models.Material.tracking_mode == "serial",
        )
    )).scalars().all()
    return {int(x) for x in rows}


async def ensure_balance_rows(
    db: AsyncSession, warehouse_id: int, keys: Iterable[tuple[int, Optional[int]]]
) -> None:
    """铺平库存行（幂等）。`ON CONFLICT DO NOTHING` 不带 target（两条部分唯一索引）。

    一物一码物料跳过（真源是资产台账，不铺数量余额行）。
    """
    uniq = {(int(m), (int(l) if l else None)) for m, l in keys}
    serial = await _non_serial_ids(db, {m for m, _ in uniq})
    for material_id, location_id in uniq:
        if material_id in serial:
            continue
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
        raise DomainError(
            f"库存行初始化失败：warehouse_id={warehouse_id} material_id={material_id} "
            f"location_id={location_id}（ensure_balance_rows 之后仍取不到，请检查唯一约束/库位）",
            500,
        )
    return bal


async def lock_balances_sorted(
    db: AsyncSession, keys: Iterable[tuple[int, int, Optional[int]]]
) -> None:
    """按 (warehouse_id, material_id, location_id) 全局排序后逐行 FOR UPDATE（防并发死锁）。"""
    uniq = {(int(w), int(m), (int(l) if l else None)) for w, m, l in keys}
    serial = await _non_serial_ids(db, {m for _, m, _ in uniq})
    ordered = sorted(uniq, key=lambda k: (k[0], k[1], k[2] is not None, k[2] or 0))
    for wid, mid, lid in ordered:
        if mid in serial:
            continue   # 一物一码无数量余额行（真源是资产台账）
        await lock_balance(db, wid, mid, lid)


def apply_out_supplier(
    bal: models.StockBalance, qty: Decimal, unit_cost: Decimal
) -> tuple[Decimal, Decimal, Decimal]:
    """供应商仓出库：允许负库存，金额同样为负（采购发出量台账）。"""
    cur_qty = _d(bal.qty)
    cur_amount = _d(bal.amount)
    out_amount = _q2(qty * unit_cost)
    return out_amount, _q4(cur_qty - qty), _q2(cur_amount - out_amount)


def apply_out_normal(
    bal: models.StockBalance, qty: Decimal, label: str = ""
) -> tuple[Decimal, Decimal, Decimal]:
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
    """入库后余额，返回 ``(new_qty, new_amount)``。"""
    return _q4(_d(bal.qty) + qty), _q2(_d(bal.amount) + amount)


def avg_cost(bal: models.StockBalance) -> Decimal:
    """余额均价 = 金额 / 数量（派生不落库）；qty=0 时返回 0。"""
    q = _d(bal.qty)
    return _q6(_d(bal.amount) / q) if q else _ZERO


def set_balance(balance, new_qty, new_amount) -> None:
    """**唯一允许改余额值的地方**（R-0321）；调用方必须紧接着写一条流水（本模块内）。"""
    balance.qty, balance.amount = new_qty, new_amount


# ============================== 来源 / 流水 ==============================
async def contracts_of_source(
    db: AsyncSession, order: models.WhTransferOrder,
) -> tuple[Optional[int], Optional[int]]:
    """从移动单的来源解析合同维度（采购合同, 供货合同）；取不到给 None，不猜。"""
    if not order.source_id:
        return None, None
    row: Any = None
    if order.source_type == "purchase_arrival":
        row = await db.get(models.PurchaseArrival, int(order.source_id))
        if row is None:
            return None, None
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


def default_entry_origin(doc_type: str) -> str:
    """来源派生：移动/调拨 = auto；期初/盘点 = system；其余手工单据 = manual。"""
    if doc_type in ("movement", "transfer"):
        return "auto"
    if doc_type in ("init_import", "stocktake"):
        return "system"
    return "manual"


async def _write_move(
    db: AsyncSession, *,
    warehouse_id: int, location_id: Optional[int], material_id: int,
    biz_type: str, qty_delta: Decimal, amount_delta: Decimal, unit_cost: Decimal,
    balance_qty: Decimal, balance_amount: Decimal, user_id: Optional[int],
    doc_type: str, doc_id: Optional[int], doc_no: Optional[str] = None,
    doc_item_id: Optional[int] = None, entry_origin: Optional[str] = None,
    source_type: Optional[str] = None, source_id: Optional[int] = None,
    source_no: Optional[str] = None,
    purchase_contract_id: Optional[int] = None, supply_contract_id: Optional[int] = None,
    remark: Optional[str] = None,
) -> models.StockMove:
    """流水写入的**唯一实现**（append-only）。

    移动单 / 调拨（doc_type in movement·transfer）自动按 doc_id 解析合同维度；
    调用方已显式给合同时不覆盖。
    """
    pc, sc = purchase_contract_id, supply_contract_id
    if doc_type in ("movement", "transfer") and doc_id and pc is None and sc is None:
        order = await db.get(models.WhTransferOrder, int(doc_id))
        if order is not None:
            pc, sc = await contracts_of_source(db, order)
    mv = models.StockMove(
        warehouse_id=warehouse_id, location_id=location_id, material_id=material_id,
        biz_type=biz_type, qty_delta=qty_delta, amount_delta=amount_delta, unit_cost=unit_cost,
        balance_qty=balance_qty, balance_amount=balance_amount,
        doc_type=doc_type, doc_id=doc_id, doc_no=doc_no, doc_item_id=doc_item_id,
        source_type=source_type, source_id=source_id, source_no=source_no,
        operator_id=user_id, remark=remark,
        entry_origin=entry_origin or default_entry_origin(doc_type),
        purchase_contract_id=pc, supply_contract_id=sc,
    )
    db.add(mv)
    await db.flush()
    return mv


# ============================== 资产台账（serial 真源） ==============================
async def asset_stock_snapshot(
    db: AsyncSession, warehouse_id: int, material_id: int, location_id: Any = _UNSET,
) -> tuple[Decimal, Decimal]:
    """一物一码在仓快照 ``(件数, 成本合计)`` —— 由资产台账派生（唯一口径）。

    `location_id` 传值则按库位过滤；不传（`_UNSET`）统计该仓全部。
    """
    q = select(
        func.count(models.InventoryAsset.id),
        func.coalesce(func.sum(models.InventoryAsset.unit_cost), 0),
    ).where(
        models.InventoryAsset.warehouse_id == int(warehouse_id),
        models.InventoryAsset.material_id == int(material_id),
        models.InventoryAsset.status.in_(SERIAL_STOCK_STATUSES),
    )
    if location_id is not _UNSET:
        q = q.where(models.InventoryAsset.location_id.is_(None) if not location_id
                    else models.InventoryAsset.location_id == int(location_id))
    row = (await db.execute(q)).one()
    return _q4(row[0] or 0), _q2(row[1] or 0)


def _append_remark(a: models.InventoryAsset, note: str) -> None:
    a.remark = f"{a.remark}｜{note}" if a.remark else note


def _apply_asset_attrs(a: models.InventoryAsset, attrs: dict) -> None:
    unknown = set(attrs) - ASSET_ATTR_KEYS
    if unknown:
        raise InvalidError(f"统一出入库动作不支持写资产字段：{sorted(unknown)}")
    for k, v in attrs.items():
        setattr(a, k, v)


async def _bind_doc_assets(
    db: AsyncSession, *, link: Optional[tuple[str, int, Optional[int], str]],
    assets: Sequence[models.InventoryAsset],
) -> None:
    """把资产挂到单据（`link = (doc_type, doc_id, doc_item_id, role)`）。"""
    if not link or not assets:
        return
    dt, did, item_id, role = link
    for a in assets:
        db.add(models.WhDocAsset(
            doc_type=dt, doc_id=int(did), doc_item_id=item_id,
            asset_id=int(a.id), role=role,
        ))
    await db.flush()


@dataclass
class NewAssets:
    """入库建码参数（一物一码，`stock_in(new_assets=...)`）。

    建码数量 = 入库数量 − 已随 `assets` 传入的既有件数（纯建码时 assets 为空 ⇒ 建 qty 件）。
    """
    vendor_serials: Optional[Sequence[str]] = None
    purchase_contract_id: Optional[int] = None
    supply_contract_id: Optional[int] = None
    customer_id: Optional[int] = None
    status: str = ASSET_IN_STOCK


@dataclass
class StockResult:
    """一次统一动作的结果（余额/金额/涉及资产）。"""
    qty: Decimal
    amount: Decimal
    unit_cost: Decimal
    balance_qty: Decimal = _ZERO
    balance_amount: Decimal = _ZERO
    assets: list = field(default_factory=list)
    move: Optional[models.StockMove] = None


@dataclass
class PendingResult:
    """一次待检量动作的结果（M-15）。

    ``qty``/``amount`` 是本次进出待检量的数量与成本；``pending_*`` 是变动后待检结存；
    ``available_*`` 是变动后**可用**结存（待检入库时不变，检验放行时增加）。
    """
    qty: Decimal
    amount: Decimal
    unit_cost: Decimal
    pending_qty: Decimal
    pending_amount: Decimal
    available_qty: Decimal = _ZERO
    available_amount: Decimal = _ZERO
    log_id: Optional[int] = None


def _check_doc_item_assets(
    assets: Sequence[models.InventoryAsset], qty: Decimal, *, need: bool, label: str,
) -> None:
    if not need:
        return
    n = int(qty)
    if qty != n:
        raise InvalidError(f"{label}：一物一码物料只能整件（当前 {qty:g}）")
    if len(assets) != n:
        raise InvalidError(f"{label}：一物一码必须逐件指定资产（数量 {n}，实际 {len(assets)} 件）")


async def stock_in(
    db: AsyncSession, *,
    warehouse: models.Warehouse,
    location_id: Optional[int],
    material_id: int,
    qty,
    biz_type: str,
    doc_type: str,
    doc_id: Optional[int],
    doc_no: Optional[str] = None,
    doc_item_id: Optional[int] = None,
    user_id: Optional[int] = None,
    amount: Any = None,
    unit_cost: Any = None,
    entry_origin: Optional[str] = None,
    source_type: Optional[str] = None,
    source_id: Optional[int] = None,
    source_no: Optional[str] = None,
    purchase_contract_id: Optional[int] = None,
    supply_contract_id: Optional[int] = None,
    remark: Optional[str] = None,
    new_assets: Optional[NewAssets] = None,
    assets: Optional[Sequence[models.InventoryAsset]] = None,
    asset_attrs: Optional[dict] = None,
    doc_link: Optional[tuple[str, int, Optional[int], str]] = None,
    remark_append: Optional[str] = None,
) -> StockResult:
    """**入库动作**（唯一入口）：数量物料改余额+写流水；一物一码动资产台账+写事件流水。

    - 数量物料：`apply_in`（纯加法），余额不足/溢出不适用。
    - 一物一码：**不写 `stock_balances`**；`assets` 给出既入库件（改仓/状态/归属），
      `new_assets` 给出建码参数；两者都不给 = 仅登记事件（货已由别处动作转入本仓）。
    """
    q = _q4(qty)
    if q <= 0:
        raise InvalidError("入库数量必须大于 0")
    mid, wid = int(material_id), int(warehouse.id)
    mat = await db.get(models.Material, mid)
    serial = mat is not None and (mat.tracking_mode or "quantity") == "serial"
    amt = _q2(amount) if amount is not None else _q2(_d(unit_cost) * q)
    uc = _q6(unit_cost) if unit_cost is not None else (_q6(_d(amt) / q) if q else _ZERO)

    if serial:
        touched = await _apply_assets_in(
            db, warehouse=warehouse, location_id=location_id, material_id=mid, qty=q,
            unit_cost=uc, new_assets=new_assets, assets=list(assets or []),
            asset_attrs=asset_attrs or {}, doc_link=doc_link,
            remark_append=remark_append, doc_type=doc_type, doc_id=doc_id,
            doc_item_id=doc_item_id,
        )
        bq, ba = await asset_stock_snapshot(db, wid, mid)
        move = await _write_move(
            db, warehouse_id=wid, location_id=location_id, material_id=mid, biz_type=biz_type,
            qty_delta=q, amount_delta=amt, unit_cost=uc, balance_qty=bq, balance_amount=ba,
            user_id=user_id, doc_type=doc_type, doc_id=doc_id, doc_no=doc_no,
            doc_item_id=doc_item_id, entry_origin=entry_origin, source_type=source_type,
            source_id=source_id, source_no=source_no,
            purchase_contract_id=purchase_contract_id, supply_contract_id=supply_contract_id,
            remark=remark,
        )
        return StockResult(q, amt, uc, bq, ba, touched, move)

    await ensure_balance_rows(db, wid, [(mid, location_id)])
    bal = await lock_balance(db, wid, mid, location_id)
    new_q, new_a = apply_in(bal, q, amt)
    set_balance(bal, new_q, new_a)
    move = await _write_move(
        db, warehouse_id=wid, location_id=location_id, material_id=mid, biz_type=biz_type,
        qty_delta=q, amount_delta=amt, unit_cost=uc, balance_qty=new_q, balance_amount=new_a,
        user_id=user_id, doc_type=doc_type, doc_id=doc_id, doc_no=doc_no,
        doc_item_id=doc_item_id, entry_origin=entry_origin, source_type=source_type,
        source_id=source_id, source_no=source_no,
        purchase_contract_id=purchase_contract_id, supply_contract_id=supply_contract_id,
        remark=remark,
    )
    return StockResult(q, amt, uc, new_q, new_a, [], move)


async def _apply_assets_in(
    db: AsyncSession, *, warehouse: models.Warehouse, location_id: Optional[int],
    material_id: int, qty: Decimal, unit_cost: Decimal,
    new_assets: Optional[NewAssets], assets: list[models.InventoryAsset],
    asset_attrs: dict, doc_link: Optional[tuple[str, int, Optional[int], str]],
    remark_append: Optional[str],
    doc_type: str, doc_id: Optional[int], doc_item_id: Optional[int],
) -> list[models.InventoryAsset]:
    """入库动作的资产台账部分：既有件入库（改仓/状态）+ 按需建码（剩余数量）。"""
    if new_assets is not None:
        _check_doc_item_assets(assets, qty, need=False, label="库存入库")
    touched: list[models.InventoryAsset] = list(assets)
    attrs = dict(asset_attrs)
    for a in assets:
        _apply_asset_attrs(a, {"warehouse_id": int(warehouse.id),
                               "location_id": int(location_id) if location_id else None, **attrs})
        if remark_append:
            _append_remark(a, remark_append)
    if new_assets is not None:
        remain = qty - len(assets)
        if remain < 0:
            raise InvalidError(f"入库数量 {qty:g} 小于随行资产件数 {len(assets)}")
        if remain > 0:
            created = await asset_service.allocate_assets_for_inbound(
                db, material_id=material_id, warehouse_id=int(warehouse.id),
                location_id=location_id, qty=remain, unit_cost=unit_cost,
                doc_type=doc_type, doc_id=int(doc_id or 0), doc_item_id=doc_item_id,
                vendor_serials=new_assets.vendor_serials,
                purchase_contract_id=new_assets.purchase_contract_id,
                supply_contract_id=new_assets.supply_contract_id,
                customer_id=new_assets.customer_id, status=new_assets.status,
            )
            touched.extend(created)
    if doc_link:
        await _bind_doc_assets(db, link=doc_link, assets=touched)
    await db.flush()
    return touched


async def stock_out(
    db: AsyncSession, *,
    warehouse: models.Warehouse,
    location_id: Optional[int],
    material_id: int,
    qty,
    biz_type: str,
    doc_type: str,
    doc_id: Optional[int],
    doc_no: Optional[str] = None,
    doc_item_id: Optional[int] = None,
    user_id: Optional[int] = None,
    amount: Any = None,
    unit_cost: Any = None,
    allow_negative: bool = False,
    entry_origin: Optional[str] = None,
    source_type: Optional[str] = None,
    source_id: Optional[int] = None,
    source_no: Optional[str] = None,
    purchase_contract_id: Optional[int] = None,
    supply_contract_id: Optional[int] = None,
    remark: Optional[str] = None,
    assets: Optional[Sequence[models.InventoryAsset]] = None,
    asset_attrs: Optional[dict] = None,
    doc_link: Optional[tuple[str, int, Optional[int], str]] = None,
    remark_append: Optional[str] = None,
) -> StockResult:
    """**出库动作**（唯一入口）：数量物料扣余额+写流水；一物一码动资产台账+写事件流水。

    - 数量物料：`allow_negative=True` = 供应商仓（允许负库存台账）；给了 `amount` 则按
      该金额出库（盘点调整 / 资产成本口径），否则走移动加权平均。
    - 一物一码：**不写 `stock_balances`**；`assets` 为本次出库的件（数量须吻合），
      `asset_attrs` 描述离库后的状态/归属（如 `status=delivered` / `scrapped`）。
      `assets` 为空 = 仅登记事件（供应商采购发出量台账）。
    """
    q = _q4(qty)
    if q <= 0:
        raise InvalidError("出库数量必须大于 0")
    mid, wid = int(material_id), int(warehouse.id)
    mat = await db.get(models.Material, mid)
    serial = mat is not None and (mat.tracking_mode or "quantity") == "serial"
    label = mat.name if mat is not None else f"物料 id={mid}"

    if serial:
        picked = list(assets or [])
        _check_doc_item_assets(picked, q, need=bool(picked), label=label)
        for a in picked:
            _apply_asset_attrs(a, dict(asset_attrs or {}))
            if remark_append:
                _append_remark(a, remark_append)
        if doc_link:
            await _bind_doc_assets(db, link=doc_link, assets=picked)
        await db.flush()
        if amount is not None:
            out_amt = _q2(amount)
        else:
            out_amt = _q2(sum((_d(a.unit_cost) for a in picked), _ZERO))
        uc = _q6(unit_cost) if unit_cost is not None else (_q6(out_amt / q) if q else _ZERO)
        bq, ba = await asset_stock_snapshot(db, wid, mid)
        move = await _write_move(
            db, warehouse_id=wid, location_id=location_id, material_id=mid, biz_type=biz_type,
            qty_delta=-q, amount_delta=-out_amt, unit_cost=uc, balance_qty=bq,
            balance_amount=ba, user_id=user_id, doc_type=doc_type, doc_id=doc_id,
            doc_no=doc_no, doc_item_id=doc_item_id, entry_origin=entry_origin,
            source_type=source_type, source_id=source_id, source_no=source_no,
            purchase_contract_id=purchase_contract_id, supply_contract_id=supply_contract_id,
            remark=remark,
        )
        return StockResult(q, out_amt, uc, bq, ba, picked, move)

    await ensure_balance_rows(db, wid, [(mid, location_id)])
    bal = await lock_balance(db, wid, mid, location_id)
    out_amt, new_q, new_a = _quantity_out_amount(bal, q, amount, unit_cost, allow_negative, label)
    set_balance(bal, new_q, new_a)
    uc = _q6(unit_cost) if unit_cost is not None and allow_negative else (
        _q6(out_amt / q) if q else _ZERO
    )
    move = await _write_move(
        db, warehouse_id=wid, location_id=location_id, material_id=mid, biz_type=biz_type,
        qty_delta=-q, amount_delta=-out_amt, unit_cost=uc, balance_qty=new_q,
        balance_amount=new_a, user_id=user_id, doc_type=doc_type, doc_id=doc_id,
        doc_no=doc_no, doc_item_id=doc_item_id, entry_origin=entry_origin,
        source_type=source_type, source_id=source_id, source_no=source_no,
        purchase_contract_id=purchase_contract_id, supply_contract_id=supply_contract_id,
        remark=remark,
    )
    return StockResult(q, out_amt, uc, new_q, new_a, [], move)


def _quantity_out_amount(
    bal: models.StockBalance, q: Decimal, amount: Any, unit_cost: Any,
    allow_negative: bool, label: str,
) -> tuple[Decimal, Decimal, Decimal]:
    """数量物料出库金额 / 新余额：显式金额优先，其次供应商台账 / 移动加权平均。"""
    if allow_negative:
        uc = _q6(unit_cost) if unit_cost is not None else _q6(avg_cost(bal))
        return apply_out_supplier(bal, q, uc)
    if amount is not None:
        cur_q, cur_a = _d(bal.qty), _d(bal.amount)
        if cur_q <= 0 or cur_q < q:
            raise InvalidError(f"库存不足：{label} 当前可用 {cur_q}，本次需出 {q}")
        new_q = _q4(cur_q - q)
        out_amt = _q2(amount)
        new_a = _ZERO if new_q == 0 else _q2(cur_a - out_amt)
        return out_amt, new_q, new_a
    return apply_out_normal(bal, q, label)


async def stock_adjust(
    db: AsyncSession, *,
    warehouse: models.Warehouse,
    location_id: Optional[int],
    material_id: int,
    qty_delta,
    amount_delta,
    biz_type: str,
    doc_type: str,
    doc_id: Optional[int],
    doc_no: Optional[str] = None,
    doc_item_id: Optional[int] = None,
    user_id: Optional[int] = None,
    unit_cost: Any = None,
    remark: Optional[str] = None,
) -> Optional[StockResult]:
    """盘点 / 期初的「按差额调整」：正差走入库、负差走出库，零数量只调金额。

    一物一码物料不可按期初/盘点数量调整（真源是资产台账，走 `stock_out`/`stock_in` 的资产动作）。
    """
    dq, da = _q4(qty_delta), _q2(amount_delta)
    if dq > 0:
        return await stock_in(
            db, warehouse=warehouse, location_id=location_id, material_id=material_id,
            qty=dq, amount=da, unit_cost=unit_cost, biz_type=biz_type, doc_type=doc_type,
            doc_id=doc_id, doc_no=doc_no, doc_item_id=doc_item_id, user_id=user_id, remark=remark,
        )
    if dq < 0:
        return await stock_out(
            db, warehouse=warehouse, location_id=location_id, material_id=material_id,
            qty=-dq, amount=-da, unit_cost=unit_cost, biz_type=biz_type, doc_type=doc_type,
            doc_id=doc_id, doc_no=doc_no, doc_item_id=doc_item_id, user_id=user_id, remark=remark,
        )
    # dq == 0：纯金额调整（例如账面 0 数量却带金额的历史脏行清零）
    await ensure_balance_rows(db, int(warehouse.id), [(int(material_id), location_id)])
    bal = await lock_balance(db, int(warehouse.id), int(material_id), location_id)
    new_a = _q2(_d(bal.amount) + da)
    set_balance(bal, _q4(bal.qty), new_a)
    move = await _write_move(
        db, warehouse_id=int(warehouse.id), location_id=location_id, material_id=int(material_id),
        biz_type=biz_type, qty_delta=_ZERO, amount_delta=da,
        unit_cost=_q6(unit_cost) if unit_cost is not None else _ZERO,
        balance_qty=_q4(bal.qty), balance_amount=new_a, user_id=user_id,
        doc_type=doc_type, doc_id=doc_id, doc_no=doc_no, doc_item_id=doc_item_id, remark=remark,
    )
    return StockResult(_ZERO, da, _q6(unit_cost or 0), _q4(bal.qty), new_a, [], move)


async def pending_in(
    db: AsyncSession, *,
    warehouse: models.Warehouse,
    material_id: int,
    qty,
    amount: Any = None,
    unit_cost: Any = None,
    biz_type: str = "in_return_pending",
    doc_type: Optional[str] = None,
    doc_id: Optional[int] = None,
    doc_no: Optional[str] = None,
    doc_item_id: Optional[int] = None,
    user_id: Optional[int] = None,
    remark: Optional[str] = None,
) -> PendingResult:
    """**待检量入库**（唯一入口，M-15）：数量物料退回处置=待检时调用。

    只增加 ``stock_balances.pending_qty/pending_amount``，**不动可用 qty/amount**，
    因此不写 ``stock_moves``（可用余额无变动），只写 ``stock_pending_logs``；
    待检货不能出库/调拨/组装/预留，检验放行走 ``pending_release``。
    """
    q = _q4(qty)
    if q <= 0:
        raise InvalidError("待检入库数量必须大于 0")
    mid, wid = int(material_id), int(warehouse.id)
    mat = await db.get(models.Material, mid)
    if mat is None:
        raise InvalidError(f"物料不存在：id={mid}")
    if (mat.tracking_mode or "quantity") == "serial":
        raise InvalidError(f"「{mat.name}」是一物一码物料，不使用待检量台账（走资产状态 pending_inspection）")

    amt = _q2(amount) if amount is not None else _q2(_d(unit_cost) * q)
    uc = _q6(unit_cost) if unit_cost is not None else (_q6(_d(amt) / q) if q else _ZERO)
    await ensure_balance_rows(db, wid, [(mid, None)])
    bal = await lock_balance(db, wid, mid, None)
    new_pq = _q4(_d(bal.pending_qty) + q)
    new_pa = _q2(_d(bal.pending_amount) + amt)
    bal.pending_qty, bal.pending_amount = new_pq, new_pa
    log = models.StockPendingLog(
        warehouse_id=wid, material_id=mid, biz_type=biz_type,
        qty_delta=q, amount_delta=amt, unit_cost=uc,
        balance_qty=new_pq, balance_amount=new_pa,
        doc_type=doc_type, doc_id=doc_id, doc_no=doc_no, doc_item_id=doc_item_id,
        operator_id=user_id, remark=remark,
    )
    db.add(log)
    await db.flush()
    return PendingResult(
        qty=q, amount=amt, unit_cost=uc, pending_qty=new_pq, pending_amount=new_pa,
        available_qty=_q4(bal.qty), available_amount=_q2(bal.amount), log_id=int(log.id),
    )


async def pending_release(
    db: AsyncSession, *,
    warehouse: models.Warehouse,
    material_id: int,
    qty,
    biz_type: str = "inspect_release",
    doc_type: str = "pending",
    doc_id: Optional[int] = None,
    doc_no: Optional[str] = None,
    user_id: Optional[int] = None,
    remark: Optional[str] = None,
) -> PendingResult:
    """**检验放行**（M-15）：待检量 → 可用库存。

    1. 从 ``pending_qty/pending_amount`` 按待检均价扣减（整批放行带走全部尾差金额）；
    2. 写一条 ``stock_pending_logs`` 负数流水（待检台账，留给审计）；
    3. 调 ``stock_in`` 把该批成本计入可用余额并写 ``stock_moves``（biz_type=inspect_release）。
    """
    q = _q4(qty)
    if q <= 0:
        raise InvalidError("检验放行数量必须大于 0")
    mid, wid = int(material_id), int(warehouse.id)
    mat = await db.get(models.Material, mid)
    if mat is None:
        raise InvalidError(f"物料不存在：id={mid}")
    if (mat.tracking_mode or "quantity") == "serial":
        raise InvalidError(f"「{mat.name}」是一物一码物料，不使用待检量台账（走资产状态 pending_inspection）")

    await ensure_balance_rows(db, wid, [(mid, None)])
    bal = await lock_balance(db, wid, mid, None)
    pq, pa = _d(bal.pending_qty), _d(bal.pending_amount)
    if pq <= 0 or pq < q:
        raise InvalidError(
            f"待检量不足：{mat.name} 当前待检 {pq:g}，本次放行 {q:g}"
        )
    if q == pq:
        out_amt = _q2(pa)
        new_pq, new_pa = _ZERO, _ZERO
    else:
        out_amt = _q2(pa / pq * q)
        new_pq = _q4(pq - q)
        new_pa = _q2(pa - out_amt)
        if new_pq == 0:
            out_amt, new_pa = _q2(pa), _ZERO
    uc = _q6(out_amt / q) if q else _ZERO
    bal.pending_qty, bal.pending_amount = new_pq, new_pa
    await db.flush()
    log = models.StockPendingLog(
        warehouse_id=wid, material_id=mid, biz_type=biz_type,
        qty_delta=-q, amount_delta=-out_amt, unit_cost=uc,
        balance_qty=new_pq, balance_amount=new_pa,
        doc_type=None, doc_id=None, doc_no=None, doc_item_id=None,
        operator_id=user_id, remark=remark,
    )
    db.add(log)
    await db.flush()
    res = await stock_in(
        db, warehouse=warehouse, location_id=None, material_id=mid, qty=q,
        amount=out_amt, unit_cost=uc, biz_type=biz_type,
        doc_type=doc_type, doc_id=(int(log.id) if doc_id is None else int(doc_id)),
        doc_no=doc_no, doc_item_id=None, user_id=user_id,
        remark=remark or "检验放行（待检转可用）",
    )
    return PendingResult(
        qty=q, amount=out_amt, unit_cost=uc, pending_qty=new_pq, pending_amount=new_pa,
        available_qty=_q4(res.balance_qty), available_amount=_q2(res.balance_amount),
        log_id=int(log.id),
    )


async def relocate_asset(
    db: AsyncSession, asset: models.InventoryAsset, *, location_id: Optional[int],
) -> None:
    """同仓内挪库位（不改数量/状态/归属）：盘点问题「挪库位」用。"""
    asset.location_id = int(location_id) if location_id else None
    await db.flush()


__all__ = [
    "ASSET_ATTR_KEYS", "SERIAL_STOCK_STATUSES", "NewAssets", "PendingResult", "StockResult",
    "apply_in", "apply_out_normal", "apply_out_supplier", "asset_stock_snapshot",
    "avg_cost", "contracts_of_source", "default_entry_origin", "ensure_balance_rows",
    "lock_balance", "lock_balances_sorted", "pending_in", "pending_release",
    "relocate_asset", "set_balance", "stock_adjust", "stock_in", "stock_out",
]
