"""MCP 合同域只读工具 —— 分节构建 / 计数 / 解析（从 `contracts.py` 拆出，控 800 行门禁）。

`contract_get` 的 9/7 个关联节、各自的分页信封、复合节嵌套（pricing/receipts）、
作废过滤（`include_voided`）与 `summary` 的只计数版本都在本模块；
`contracts.py` 保留工具入口、`contract_list`、`contract_get` 主流程与可见性判定。
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ... import models
from ...constants import CONTRACT_STATUSES
from ...contract_acl import ContractType, contract_is_visible
from .. import fields as fld
from ..context import deny, page_envelope

#: 各合同类型的合法节名（顺序即 ``all`` / 响应里的节顺序）
SUPPLY_SECTIONS = (
    "items", "adjustments", "pricing", "receipts", "shipments",
    "arrivals", "transfers", "conversions", "categories",
)
PURCHASE_SECTIONS = (
    "items", "adjustments", "pricing", "receipts", "shipments",
    "arrivals", "signoffs",
)
SECTIONS_BY_TYPE = {"supply": SUPPLY_SECTIONS, "purchase": PURCHASE_SECTIONS}


def _parse_contract_type(value: Any) -> ContractType:
    norm = str(value or "").strip().lower()
    if norm == "supply":
        return ContractType.SUPPLY
    if norm == "purchase":
        return ContractType.PURCHASE
    deny("contract_type 仅支持 supply / purchase")


def _validate_status(status: Any) -> str:
    st = str(status or "").strip()
    if st and st not in CONTRACT_STATUSES:
        deny("status 仅支持 " + " / ".join(CONTRACT_STATUSES))
    return st


def _parse_sections(raw: Any, ctype: ContractType) -> tuple[list[str], bool]:
    """解析 ``sections`` → (本次返回的节名列表, 是否计算 summary)。

    - 缺省 / 空串 ⇒ ``["items"]`` + **计算 summary**（各节计数，供先看规模）；
    - ``all`` ⇒ 该类型全部节 + 计算 summary；
    - 逗号分隔的显式子集 ⇒ 仅这些节、**不计算 summary**；非法节名 → 拒绝并列出合法节。
    """
    allowed = SECTIONS_BY_TYPE[ctype.value]
    norm = str(raw or "").strip().lower()
    if norm == "":
        return ["items"], True
    if norm == "all":
        return list(allowed), True
    selected: list[str] = []
    for part in norm.split(","):
        name = part.strip()
        if not name:
            continue
        if name not in allowed:
            deny(
                f"非法节名：{name}；{ctype.value} 合同的合法节：{', '.join(allowed)}"
            )
        if name not in selected:
            selected.append(name)
    if not selected:
        deny(f"sections 不能为空；{ctype.value} 合同的合法节：{', '.join(allowed)}")
    # 固定按合法节顺序返回，避免调用方传参顺序影响响应结构
    return [s for s in allowed if s in selected], False


async def _simple_page(
    db: AsyncSession, model, conds: list, *, limit: int, offset: int, order_col=None
) -> tuple[list, int]:
    """单表分页：先 COUNT 再取当前页（排序固定 id ASC）。"""
    order_col = order_col if order_col is not None else model.id
    total = int(
        (await db.execute(select(func.count()).select_from(model).where(*conds))).scalar_one()
    )
    rows = (
        await db.execute(
            select(model).where(*conds).order_by(order_col.asc()).limit(limit).offset(offset)
        )
    ).scalars().all()
    return list(rows), total


async def _sec_items(
    db: AsyncSession, contract, ctype: ContractType, limit: int, offset: int,
    *, include_voided: bool = False,
) -> dict:
    model: Any
    fkey: str
    if ctype is ContractType.SUPPLY:
        model, fkey = models.SupplyItem, "supply_items"
    else:
        model, fkey = models.PurchaseItem, "purchase_items"
    conds = [model.contract_id == contract.id, model.deleted_at.is_(None)]
    rows, total = await _simple_page(db, model, conds, limit=limit, offset=offset)
    lookups = {
        "materials": await fld.load_materials(db, [r.material_id for r in rows]),
        "users": await fld.load_users(db, [r.created_by for r in rows]),
    }
    items = [fld.project(r, fld.FIELDS[fkey], lookups) for r in rows]
    return page_envelope(items, total, limit, offset)


async def _sec_adjustments(
    db: AsyncSession, contract, ctype: ContractType, limit: int, offset: int,
    *, include_voided: bool = False,
) -> dict:
    adj_model: Any
    item_model: Any
    fkey: str
    if ctype is ContractType.SUPPLY:
        adj_model, item_model = models.SupplyQtyAdjustment, models.SupplyItem
        fkey = "supply_qty_adjustments"
    else:
        adj_model, item_model = models.PurchaseQtyAdjustment, models.PurchaseItem
        fkey = "purchase_qty_adjustments"
    join_cond = adj_model.item_id == item_model.id
    where = [item_model.contract_id == contract.id]
    total = int(
        (
            await db.execute(
                select(func.count()).select_from(adj_model).join(item_model, join_cond).where(*where)
            )
        ).scalar_one()
    )
    rows = (
        await db.execute(
            select(adj_model)
            .join(item_model, join_cond)
            .where(*where)
            .order_by(adj_model.id.asc())
            .limit(limit)
            .offset(offset)
        )
    ).scalars().all()
    users = await fld.load_users(db, [r.adjusted_by for r in rows])
    items = [fld.project(r, fld.FIELDS[fkey], {"users": users}) for r in rows]
    return page_envelope(items, total, limit, offset)


async def _sec_pricing(
    db: AsyncSession, contract, ctype: ContractType, limit: int, offset: int,
    *, include_voided: bool = False,
) -> dict:
    model: Any
    ded_model: Any
    if ctype is ContractType.SUPPLY:
        model = models.PricingApply
        ded_model = models.SupplyPricingDeduction
        fkey, dfkey = "pricing_applies", "supply_pricing_deductions"
        owner_type = "supply"
    else:
        model = models.PurchasePricingApply
        ded_model = models.PurchasePricingDeduction
        fkey, dfkey = "purchase_pricing_applies", "purchase_pricing_deductions"
        owner_type = "purchase"
    conds = [model.contract_id == contract.id]
    if not include_voided:
        conds.append(model.voided_at.is_(None))
    rows, total = await _simple_page(db, model, conds, limit=limit, offset=offset)
    ids = [r.id for r in rows]
    ded_by_apply: dict[int, list] = {}
    lump_by_apply: dict[int, list] = {}
    if ids:
        deds = (
            await db.execute(
                select(ded_model)
                .where(or_(ded_model.pricing_apply_id.in_(ids), ded_model.lump_pricing_apply_id.in_(ids)))
                .order_by(ded_model.id.asc())
            )
        ).scalars().all()
        for d in deds:
            if d.pricing_apply_id in ids:
                ded_by_apply.setdefault(d.pricing_apply_id, []).append(
                    fld.project(d, fld.FIELDS[dfkey])
                )
            if d.lump_pricing_apply_id in ids:
                lump_by_apply.setdefault(d.lump_pricing_apply_id, []).append(
                    fld.project(d, fld.FIELDS[dfkey])
                )
    users = await fld.load_users(db, [r.created_by for r in rows])
    items = []
    for r in rows:
        item = fld.project(r, fld.FIELDS[fkey], {"users": users})
        item["deductions"] = ded_by_apply.get(r.id, [])
        item["lump_deductions"] = lump_by_apply.get(r.id, [])
        items.append(item)

    # 合同级尾差补差（owner_type + owner_id = 本合同）
    r_rows = (
        await db.execute(
            select(models.RoundingAdjustment)
            .where(
                models.RoundingAdjustment.owner_type == owner_type,
                models.RoundingAdjustment.owner_id == contract.id,
            )
            .order_by(models.RoundingAdjustment.id.asc())
        )
    ).scalars().all()
    r_users = await fld.load_users(db, [r.created_by for r in r_rows])
    env = page_envelope(items, total, limit, offset)
    env["rounding_adjustments"] = [
        fld.project(r, fld.FIELDS["rounding_adjustments"], {"users": r_users}) for r in r_rows
    ]
    return env


async def _filter_visible_matches(
    db: AsyncSession, matches: list, ctype: ContractType, *, user, perms: dict, is_super: bool
) -> list:
    """资金匹配按「另一侧合同也可见」过滤（设计 §5.3 映射注）。"""
    if not matches:
        return []
    if ctype is ContractType.SUPPLY:
        other_ids = {m.payment_id for m in matches}
        other_rows = (await db.execute(
            select(models.PurchasePayment.id, models.PurchasePayment.contract_id)
            .where(models.PurchasePayment.id.in_(other_ids))
        )).all()
        other_type = ContractType.PURCHASE
    else:
        other_ids = {m.collection_id for m in matches}
        other_rows = (await db.execute(
            select(models.SupplyCollection.id, models.SupplyCollection.contract_id)
            .where(models.SupplyCollection.id.in_(other_ids))
        )).all()
        other_type = ContractType.SUPPLY
    other_contract = {int(row_id): int(cid) for row_id, cid in other_rows}
    ok_contracts: dict[int, bool] = {}
    allowed = []
    for m in matches:
        other_row_id = m.payment_id if ctype is ContractType.SUPPLY else m.collection_id
        oc = other_contract.get(int(other_row_id))
        if oc is None:
            continue
        if oc not in ok_contracts:
            ok_contracts[oc] = contract_is_visible(
                user.permissions or [], perms, other_type, oc, is_super_admin=is_super
            )
        if ok_contracts[oc]:
            allowed.append(m)
    return allowed


async def _sec_receipts(
    db: AsyncSession, contract, ctype: ContractType, limit: int, offset: int,
    *, user, perms: dict, is_super: bool, include_voided: bool = False,
) -> dict:
    """收款/付款节：行内嵌 shares / payment_matches；信封附 amount_events。

    ⚠️ 设计 §5.3 映射注：``payment_matches`` 只返回**关联双方合同均可见**的行 ——
    资金匹配一行连接「供货收款（供货合同）↔ 采购付款（采购合同）」，若调用方只能看
    供货合同 A 而看不到对应的采购合同 P，返回该匹配会泄露 P 的付款 id/金额 ⇒ 必须按
    另一侧合同做可见性判定（与 ``contract_is_visible`` 同源）。
    """
    model: Any
    item_model: Any
    if ctype is ContractType.SUPPLY:
        model, fkey = models.SupplyCollection, "supply_collections"
        share_model: Any = models.SupplyCollectionShare
        share_fk, share_fkey = "collection_id", "supply_collection_shares"
        share_item_fk = "supply_item_id"
        match_attr = "collection_id"
        match_fk = models.PaymentMatch.collection_id
        item_model = models.SupplyItem
        side = "supply"
    else:
        model, fkey = models.PurchasePayment, "purchase_payments"
        share_model = models.PurchasePaymentShare
        share_fk, share_fkey = "payment_id", "purchase_payment_shares"
        share_item_fk = "purchase_item_id"
        match_attr = "payment_id"
        match_fk = models.PaymentMatch.payment_id
        item_model = models.PurchaseItem
        side = "purchase"
    conds = [model.contract_id == contract.id]
    if not include_voided:
        conds.append(model.voided_at.is_(None))
    rows, total = await _simple_page(db, model, conds, limit=limit, offset=offset)
    ids = [r.id for r in rows]
    shares_by: dict[int, list] = {}
    matches_by: dict[int, list] = {}
    if ids:
        shares = (
            await db.execute(
                select(share_model)
                .where(getattr(share_model, share_fk).in_(ids))
                .order_by(share_model.id.asc())
            )
        ).scalars().all()
        share_item_ids = [getattr(s, share_item_fk) for s in shares]
        item_map = {}
        if share_item_ids:
            item_map = {
                it.id: it
                for it in (
                    await db.execute(select(item_model).where(item_model.id.in_(set(share_item_ids))))
                ).scalars().all()
            }
        for s in shares:
            shares_by.setdefault(getattr(s, share_fk), []).append(
                fld.project(s, fld.FIELDS[share_fkey], {"items": item_map})
            )
        matches = (
            await db.execute(
                select(models.PaymentMatch).where(match_fk.in_(ids)).order_by(models.PaymentMatch.id.asc())
            )
        ).scalars().all()
        allowed_matches = await _filter_visible_matches(
            db, list(matches), ctype, user=user, perms=perms, is_super=is_super
        )
        m_users = await fld.load_users(db, [m.created_by for m in allowed_matches])
        for m in allowed_matches:
            matches_by.setdefault(getattr(m, match_attr), []).append(
                fld.project(m, fld.FIELDS["payment_matches"], {"users": m_users})
            )
    users = await fld.load_users(db, [r.created_by for r in rows])
    items = []
    for r in rows:
        item = fld.project(r, fld.FIELDS[fkey], {"users": users})
        item["shares"] = shares_by.get(r.id, [])
        item["payment_matches"] = matches_by.get(r.id, [])
        items.append(item)

    # 本合同明细的金额变动流水（amount_events 按 side + item_id 多态关联；无 FK）
    item_ids = [x[0] for x in (await db.execute(
        select(item_model.id).where(item_model.contract_id == contract.id)
    )).all()]
    events: list[Any] = []
    if item_ids:
        events = list((
            await db.execute(
                select(models.AmountEvent)
                .where(models.AmountEvent.side == side, models.AmountEvent.item_id.in_(item_ids))
                .order_by(models.AmountEvent.id.asc())
            )
        ).scalars().all())
    env = page_envelope(items, total, limit, offset)
    env["amount_events"] = [fld.project(e, fld.FIELDS["amount_events"]) for e in events]
    return env


async def _sec_shipments(
    db: AsyncSession, contract, ctype: ContractType, limit: int, offset: int,
    *, include_voided: bool = False,
) -> dict:
    model: Any
    fkey: str
    if ctype is ContractType.SUPPLY:
        model, fkey = models.SupplyShipment, "supply_shipments"
        wh_attrs = ("from_warehouse_id", "to_warehouse_id")
    else:
        model, fkey = models.PurchaseOrder, "purchase_orders"
        wh_attrs = ("deliver_to_warehouse_id", "from_warehouse_id")
    conds = [model.contract_id == contract.id]
    if not include_voided:
        conds.append(model.voided_at.is_(None))
    rows, total = await _simple_page(db, model, conds, limit=limit, offset=offset)
    lookups = {
        "users": await fld.load_users(db, [r.created_by for r in rows]),
        "warehouses": await fld.load_warehouses(
            db, [getattr(r, a) for r in rows for a in wh_attrs]
        ),
    }
    items = [fld.project(r, fld.FIELDS[fkey], lookups) for r in rows]
    return page_envelope(items, total, limit, offset)


async def _sec_arrivals(
    db: AsyncSession, contract, ctype: ContractType, limit: int, offset: int,
    *, include_voided: bool = False,
) -> dict:
    if ctype is ContractType.SUPPLY:
        src_model, ship_model = models.SupplyArrivalSource, models.SupplyShipment
        join_cond = src_model.supply_shipment_id == ship_model.id
        where = [ship_model.contract_id == contract.id]
        if not include_voided:
            where.append(ship_model.voided_at.is_(None))
        total = int(
            (
                await db.execute(
                    select(func.count()).select_from(src_model).join(ship_model, join_cond).where(*where)
                )
            ).scalar_one()
        )
        rows = (
            await db.execute(
                select(src_model)
                .join(ship_model, join_cond)
                .where(*where)
                .order_by(src_model.id.asc())
                .limit(limit)
                .offset(offset)
            )
        ).scalars().all()
        arr_ids = [r.purchase_arrival_id for r in rows]
        arrivals = {}
        if arr_ids:
            arrivals = {
                a.id: a
                for a in (
                    await db.execute(select(models.PurchaseArrival).where(models.PurchaseArrival.id.in_(set(arr_ids))))
                ).scalars().all()
            }
        contract_ids = [a.contract_id for a in arrivals.values()]
        contracts = {}
        if contract_ids:
            contracts = {
                c.id: c
                for c in (
                    await db.execute(
                        select(models.PurchaseContract).where(models.PurchaseContract.id.in_(set(contract_ids)))
                    )
                ).scalars().all()
            }
        p_item_ids = [a.item_id for a in arrivals.values()]
        p_items = {}
        if p_item_ids:
            p_items = {
                it.id: it
                for it in (
                    await db.execute(select(models.PurchaseItem).where(models.PurchaseItem.id.in_(set(p_item_ids))))
                ).scalars().all()
            }
        lookups = {
            "purchase_arrivals": arrivals,
            "purchase_contracts": contracts,
            "purchase_items": p_items,
            "materials": await fld.load_materials(db, [it.material_id for it in p_items.values()]),
        }
        items = [fld.project(r, fld.FIELDS["supply_arrival_sources"], lookups) for r in rows]
        return page_envelope(items, total, limit, offset)

    model, fkey = models.PurchaseArrival, "purchase_arrivals"
    conds = [model.contract_id == contract.id]
    if not include_voided:
        conds.append(model.voided_at.is_(None))
    rows, total = await _simple_page(db, model, conds, limit=limit, offset=offset)
    lookups = {
        "users": await fld.load_users(db, [r.created_by for r in rows]),
        "warehouses": await fld.load_warehouses(
            db, [r.warehouse_id for r in rows] + [r.from_warehouse_id for r in rows]
        ),
    }
    items = [fld.project(r, fld.FIELDS[fkey], lookups) for r in rows]
    return page_envelope(items, total, limit, offset)


async def _sec_signoffs(
    db: AsyncSession, contract, ctype: ContractType, limit: int, offset: int,
    *, include_voided: bool = False,
) -> dict:
    model, fkey = models.PurchaseSignoff, "purchase_signoffs"
    conds = [model.contract_id == contract.id]
    rows, total = await _simple_page(db, model, conds, limit=limit, offset=offset)
    lookups = {
        "users": await fld.load_users(db, [r.created_by for r in rows]),
        "warehouses": await fld.load_warehouses(db, [r.warehouse_id for r in rows]),
    }
    items = [fld.project(r, fld.FIELDS[fkey], lookups) for r in rows]
    return page_envelope(items, total, limit, offset)


async def _sec_transfers(
    db: AsyncSession, contract, ctype: ContractType, limit: int, offset: int,
    *, include_voided: bool = False,
) -> dict:
    model, fkey = models.TransferRecord, "transfer_records"
    conds = [model.contract_id == contract.id]
    if not include_voided:
        conds.append(model.voided_at.is_(None))
    rows, total = await _simple_page(db, model, conds, limit=limit, offset=offset)
    lookups = {
        "users": await fld.load_users(db, [r.created_by for r in rows]),
        "warehouses": await fld.load_warehouses(
            db, [r.from_warehouse_id for r in rows] + [r.to_warehouse_id for r in rows]
        ),
    }
    items = [fld.project(r, fld.FIELDS[fkey], lookups) for r in rows]
    return page_envelope(items, total, limit, offset)


async def _sec_conversions(
    db: AsyncSession, contract, ctype: ContractType, limit: int, offset: int,
    *, include_voided: bool = False,
) -> dict:
    model, fkey = models.SupplySkuConversion, "supply_sku_conversions"
    conds = [model.contract_id == contract.id]
    if not include_voided:
        conds.append(model.voided_at.is_(None))
    rows, total = await _simple_page(db, model, conds, limit=limit, offset=offset)
    lookups = {"users": await fld.load_users(db, [r.created_by for r in rows])}
    items = [fld.project(r, fld.FIELDS[fkey], lookups) for r in rows]
    return page_envelope(items, total, limit, offset)


async def _sec_categories(
    db: AsyncSession, contract, ctype: ContractType, limit: int, offset: int,
    *, include_voided: bool = False,
) -> dict:
    model, fkey = models.Category, "categories"
    conds = [model.contract_id == contract.id]
    rows, total = await _simple_page(db, model, conds, limit=limit, offset=offset)
    items = [fld.project(r, fld.FIELDS[fkey]) for r in rows]
    return page_envelope(items, total, limit, offset)


_SECTION_BUILDERS = {
    "items": _sec_items,
    "adjustments": _sec_adjustments,
    "pricing": _sec_pricing,
    "shipments": _sec_shipments,
    "arrivals": _sec_arrivals,
    "signoffs": _sec_signoffs,
    "transfers": _sec_transfers,
    "conversions": _sec_conversions,
    "categories": _sec_categories,
}


def _void_conds(model, include_voided: bool) -> list:
    """含 `voided_at` 的表的作废过滤条件：默认剔除作废行，`include_voided=True` 时放行。"""
    return [] if include_voided else [model.voided_at.is_(None)]


async def _count_section(
    db: AsyncSession, contract, ctype: ContractType, name: str, *, include_voided: bool = False
) -> int:
    """各节 total 的只计数版本（summary 专用，不取行）。"""
    cid = contract.id
    supply = ctype is ContractType.SUPPLY
    vc = _void_conds
    m: Any
    if name == "items":
        m = models.SupplyItem if supply else models.PurchaseItem
        stmt = select(func.count()).select_from(m).where(m.contract_id == cid, m.deleted_at.is_(None))
    elif name == "adjustments":
        adj, item = (
            (models.SupplyQtyAdjustment, models.SupplyItem) if supply
            else (models.PurchaseQtyAdjustment, models.PurchaseItem)
        )
        stmt = (
            select(func.count()).select_from(adj)
            .join(item, adj.item_id == item.id)
            .where(item.contract_id == cid)
        )
    elif name == "pricing":
        m = models.PricingApply if supply else models.PurchasePricingApply
        stmt = select(func.count()).select_from(m).where(m.contract_id == cid, *vc(m, include_voided))
    elif name == "receipts":
        m = models.SupplyCollection if supply else models.PurchasePayment
        stmt = select(func.count()).select_from(m).where(m.contract_id == cid, *vc(m, include_voided))
    elif name == "shipments":
        m = models.SupplyShipment if supply else models.PurchaseOrder
        stmt = select(func.count()).select_from(m).where(m.contract_id == cid, *vc(m, include_voided))
    elif name == "arrivals":
        if supply:
            src, ship = models.SupplyArrivalSource, models.SupplyShipment
            stmt = (
                select(func.count()).select_from(src)
                .join(ship, src.supply_shipment_id == ship.id)
                .where(ship.contract_id == cid, *vc(ship, include_voided))
            )
        else:
            m = models.PurchaseArrival
            stmt = select(func.count()).select_from(m).where(m.contract_id == cid, *vc(m, include_voided))
    elif name == "signoffs":
        m = models.PurchaseSignoff
        stmt = select(func.count()).select_from(m).where(m.contract_id == cid)
    elif name == "transfers":
        m = models.TransferRecord
        stmt = select(func.count()).select_from(m).where(m.contract_id == cid, *vc(m, include_voided))
    elif name == "conversions":
        m = models.SupplySkuConversion
        stmt = select(func.count()).select_from(m).where(m.contract_id == cid, *vc(m, include_voided))
    elif name == "categories":
        m = models.Category
        stmt = select(func.count()).select_from(m).where(m.contract_id == cid)
    else:  # pragma: no cover - _parse_sections 已拦截
        deny(f"非法节名：{name}")
    return int((await db.execute(stmt)).scalar_one())


