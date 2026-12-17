# -*- coding: utf-8 -*-
"""组装 / 拆解（R-0291 P4）。

业务原则（用户 2026-12-03 定调）
--------------------------------
- **按什么采购就按什么入库**，出入库过程不组装/拆分 ⇒ 一物一码始终成立；
- 库中单独提供组装/拆解，组装产出**新码**，拆解的旧码置 `disassembled` 留痕；
- 两者都可查历史：零件从哪来、到哪去。

只做**一层**直接子件：多级 BOM 要求每层显式组装（先把 b 组装出来，再组装 a），
不在一次操作里递归展开 —— 递归会让「这台 a 到底用了哪一批 b」在中间层失去对应关系。

拆解成本口径（用户选定）
------------------------
组件按**各自当前均价**入账，与整机账面成本的差额记 `cost_diff_amount`
（正负皆可：零件可能比整件贵），作为损益记录，不进库存科目。
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional, Sequence

from .domain_errors import DomainError, InvalidError, NotFoundError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from . import asset_service, models, stock_reservation, warehouse_bom
from .constants import (
    ASSEMBLY_DRAFT, ASSEMBLY_POSTED,
    ASSET_CONSUMED, ASSET_DISASSEMBLED, ASSET_IN_STOCK,
)
from . import warehouse_movement as wmv
from .numbering_alloc import allocate_no

_ZERO = Decimal("0")


def _q4(x) -> Decimal:
    return Decimal(str(x)).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def _q2(x) -> Decimal:
    return Decimal(str(x)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _q6(x) -> Decimal:
    return Decimal(str(x)).quantize(Decimal("0.000001"), rounding=ROUND_HALF_UP)


async def _direct_components(db: AsyncSession, product_id: int) -> list[tuple[int, Decimal]]:
    """直接子件及单位用量（一层，不递归）。"""
    edges = await warehouse_bom.active_edges(db)
    return list(edges.get(int(product_id), []))


def _ownership_of(
    assets: Sequence[models.InventoryAsset], *, action: str,
    allow_contract: bool = False, contract_id: Optional[int] = None,
) -> tuple[Optional[int], Optional[int]]:
    """取一组实物码的归属 (供货合同, 客户)，并要求完全一致（2026-12-14）。

    归属 = 当前 `contract_id` + `customer_id`。不同归属的件**不能**组合装配：
    一台成品只能有一个最终客户；混装会让交付时无法判断该走哪份合同。
    拆解同理：拆出来的件只能继承整机的归属。
    """
    keys = {(a.contract_id, a.customer_id) for a in assets}
    if len(keys) > 1:
        detail = "、".join(
            f"{a.asset_code}（合同 {a.contract_id or '无'} / 客户 {a.customer_id or '无'}）"
            for a in assets
        )
        raise InvalidError(
            f"{action}的实物归属不一致，不能混在一起：{detail}。"
            "请先把归属调整到同一份供货合同（或都为未分配）再操作"
        )
    sc_id, cust_id = keys.pop() if keys else (None, None)
    # v7 B：合同货是已承诺给客户的交付物，普通组装/拆解禁止；同合同 SKU 转换显式放行。
    if sc_id is not None and not allow_contract:
        raise InvalidError(
            f"{action}的实物已归属供货合同 #{sc_id}，合同货不能普通组装/拆解；"
            "如确需转换，请走同合同 SKU 转换"
        )
    if allow_contract and (contract_id is None or sc_id != int(contract_id)):
        raise InvalidError("同合同转换要求所有实物都属于同一份目标供货合同")
    return sc_id, cust_id


async def assemble(
    db: AsyncSession, *,
    warehouse_id: int, product_material_id: int, qty, user_id: Optional[int],
    remark: Optional[str] = None,
    labor_cost=_ZERO, labor_note: Optional[str] = None,
    allow_contract: bool = False, contract_id: Optional[int] = None,
    asset_ids: Optional[Sequence[int]] = None, is_conversion: bool = False,
    commit: bool = True,
) -> models.AssemblyOrder:
    """组装：消耗组件 → 产出整机（每个产出一枚新码）。

    ``commit=False`` 供同合同 SKU 转换等「组装 + 后续写入同一事务」的调用方使用：
    本函数只 flush，由调用方在全部写入完成后唯一提交（失败整体回滚，不留半截）。
    """
    qty = _q4(qty)
    if qty <= 0:
        raise InvalidError("组装数量必须大于 0")
    comps = await _direct_components(db, product_material_id)
    if not comps:
        raise InvalidError("该物料没有套装组成（BOM），无法组装")
    n_int = int(qty)
    if qty != n_int:
        raise InvalidError("组装数量必须为整数（整机按台产出）")

    wh = await db.get(models.Warehouse, int(warehouse_id))
    if wh is None:
        raise NotFoundError("仓库不存在")
    if wh.owner_type != models.OWNER_SELF:
        raise InvalidError("组装只能在我方仓进行")

    order = models.AssemblyOrder(
        order_no=await allocate_no(db, "AS"),
        assembly_type="assemble", warehouse_id=int(warehouse_id),
        product_material_id=int(product_material_id), qty=qty,
        status=ASSEMBLY_DRAFT, remark=remark,
        is_conversion=bool(is_conversion),
        labor_cost=_q2(Decimal(str(labor_cost or 0))), labor_note=labor_note,
    )
    db.add(order)
    await db.flush()

    total_cost = _ZERO
    consumed_assets: list[models.InventoryAsset] = []
    for comp_id, qty_per in comps:
        need = _q4(Decimal(str(qty_per)) * qty)
        if need <= 0:
            continue
        mat = await db.get(models.Material, int(comp_id))
        if mat is None:
            raise NotFoundError(f"组件物料不存在：{comp_id}")
        serial = (mat.tracking_mode or "quantity") == "serial"
        if not serial:
            avail = await stock_reservation.available_qty(db, int(comp_id), int(warehouse_id))
            if avail + Decimal("0.0001") < need:
                raise InvalidError(
                    f"组件「{mat.name}」可用库存不足：需 {need}，扣除供货预留后仅 {avail}"
                )
        if serial:
            if need != int(need):
                raise InvalidError(f"组件「{mat.name}」是一物一码，用量必须是整数（当前 {need}）")
            # 扣码 + 扣余额 + 写流水三件事必须一起发生（2026-12-10 修 R-0291 回归：
            # 此前只把码置 consumed，余额不动 ⇒ 总览/可用量/流水全线失真）。
            picked, amount = await wmv.consume_serial_assets(
                db, warehouse_id=int(warehouse_id), material_id=int(comp_id), qty=need,
                asset_ids=asset_ids,
                doc_type="assembly", doc_id=int(order.id), doc_no=order.order_no,
                user_id=user_id, remark=f"组装 {order.order_no} 耗用",
            )
            for a in picked:
                consumed_assets.append(a)
                db.add(models.AssemblyLine(
                    order_id=order.id, direction="out", material_id=int(comp_id),
                    asset_id=int(a.id), qty=_q4(1),
                    unit_cost=_q6(a.unit_cost), amount=_q2(a.unit_cost),
                ))
        else:
            await wmv.ensure_balance_rows(db, int(warehouse_id), [(int(comp_id), None)])
            bal = await wmv.lock_balance(db, int(warehouse_id), int(comp_id), None)
            unit = wmv.avg_cost(bal)
            amount = _q2(Decimal(str(unit)) * need)
            new_qty = _q4(Decimal(str(bal.qty)) - need)
            if new_qty < 0:
                raise InvalidError(f"组件「{mat.name}」库存不足：需 {need:g}，现有 {bal.qty:g}")
            new_amount = _q2(Decimal(str(bal.amount)) - amount)
            bal.qty, bal.amount = new_qty, new_amount
            await wmv.write_move_doc(
                db, warehouse_id=int(warehouse_id), location_id=None, material_id=int(comp_id),
                biz_type="out_assemble", qty_delta=-need, amount_delta=-amount,
                unit_cost=_q6(unit), balance_qty=new_qty, balance_amount=new_amount,
                user_id=user_id, doc_type="assembly", doc_id=int(order.id), doc_no=order.order_no,
                remark=f"组装 {order.order_no} 耗用",
            )
            db.add(models.AssemblyLine(
                order_id=order.id, direction="out", material_id=int(comp_id),
                asset_id=None, qty=need, unit_cost=_q6(unit), amount=amount,
            ))
        total_cost += amount

    # 2026-12-14：子件归属必须一致，成品继承该归属（合同 + 客户）。
    sc_id, cust_id = _ownership_of(
        consumed_assets, action="组合装配", allow_contract=allow_contract, contract_id=contract_id,
    )
    # R-0329：成品成本 = Σ组件成本 + 加工费。
    #   加工费按**整单一次**计入，再按产出数量摊到每台 —— 装 2 台花 100 元，每台 +50。
    labor = _q2(Decimal(str(getattr(order, "labor_cost", 0) or 0)))
    if labor:
        total_cost = _q2(total_cost + labor)
    unit_cost_a = _q2(total_cost / qty) if qty else _ZERO
    # 产出整机：一物一码 → 逐台建码；数量记账（标准件套装，如演示盆栽）→ 只加数量，不建码。
    #   判据取**成品物料**的 tracking_mode：要求「按批管理」的成品硬建码，会让盘点与
    #   库存口径多出一层无用粒度（每盆花都要贴码，现场不会这么做）。
    pm = await db.get(models.Material, int(product_material_id))
    if pm is None:
        # R-0320：原来直接 .tracking_mode —— 成品物料被删时组装直接 500（真隐患）
        raise NotFoundError(f"成品物料不存在：{product_material_id}")
    serial_product = (pm.tracking_mode or "quantity") == "serial"
    produced: list[models.InventoryAsset] = []
    if serial_product:
        produced = await asset_service.allocate_assets_for_inbound(
            db, material_id=int(product_material_id), warehouse_id=int(warehouse_id),
            location_id=None, qty=qty, unit_cost=unit_cost_a,
            doc_type="assembly", doc_id=int(order.id), doc_item_id=None,
            supply_contract_id=sc_id, customer_id=cust_id,
        )
        if not produced:
            raise DomainError("一物一码成品应产出实物码，但未生成——请检查asset_service", 500)
        for a in produced:
            db.add(models.AssemblyLine(
                order_id=order.id, direction="in", material_id=int(product_material_id),
                asset_id=int(a.id), qty=_q4(1), unit_cost=_q6(a.unit_cost), amount=_q2(a.unit_cost),
            ))
        # 子件指向产出件（按顺序分段：批量组装时第 i 台对应第 i 组零件）
        if consumed_assets:
            per_product = len(consumed_assets) // n_int if n_int else 0
            for idx, a in enumerate(produced):
                seg = consumed_assets[idx * per_product:(idx + 1) * per_product]
                for child in seg:
                    child.parent_asset_id = int(a.id)
    else:
        db.add(models.AssemblyLine(
            order_id=order.id, direction="in", material_id=int(product_material_id),
            asset_id=None, qty=qty, unit_cost=_q6(unit_cost_a), amount=_q2(total_cost),
        ))

    await wmv.ensure_balance_rows(db, int(warehouse_id), [(int(product_material_id), None)])
    bal_a = await wmv.lock_balance(db, int(warehouse_id), int(product_material_id), None)
    na_qty = _q4(Decimal(str(bal_a.qty)) + qty)
    na_amount = _q2(Decimal(str(bal_a.amount)) + total_cost)
    bal_a.qty, bal_a.amount = na_qty, na_amount
    await wmv.write_move_doc(
        db, warehouse_id=int(warehouse_id), location_id=None, material_id=int(product_material_id),
        biz_type="in_assemble", qty_delta=qty, amount_delta=total_cost,
        unit_cost=_q6(unit_cost_a), balance_qty=na_qty, balance_amount=na_amount,
        user_id=user_id, doc_type="assembly", doc_id=int(order.id), doc_no=order.order_no,
        remark=f"组装 {order.order_no} 产出 {n_int} 台",
    )

    order.status = ASSEMBLY_POSTED
    order.total_cost = _q2(total_cost)
    order.output_cost = _q2(total_cost)
    order.cost_diff_amount = _ZERO
    order.posted_by = user_id
    order.posted_at = datetime.now(timezone.utc)
    await db.flush()
    if commit:
        await db.commit()
    await db.refresh(order)
    return order

async def disassemble(
    db: AsyncSession, *,
    warehouse_id: int, product_material_id: int,
    asset_ids: Optional[Sequence[int]] = None, qty: Optional[Decimal] = None,
    component_prices: Optional[dict[int, Decimal]] = None,
    user_id: Optional[int], remark: Optional[str] = None,
) -> models.AssemblyOrder:
    """拆解：整机 → 零件（旧码置 `disassembled` 留痕）。

    `component_prices`：人工填写的零件单价（预检时没有历史价的缺口），优先于均价/历史价。

    成本口径（用户选定）：零件按**各自当前均价**入账，与整机账面成本的差额记
    `cost_diff_amount`（正负皆可），作为损益记录，不进库存科目。

    子件恢复优先：如果这台 a 是「组装出来的」，它身上挂着原来的 b/c（status=consumed）——
    优先**恢复原码**（保留追溯链），不足部分才新建码（a 是从外部采购的成品时走这条）。
    """
    comps = await _direct_components(db, product_material_id)
    if not comps:
        raise InvalidError("该物料没有套装组成（BOM），无法拆解")
    wh = await db.get(models.Warehouse, int(warehouse_id))
    if wh is None:
        raise NotFoundError("仓库不存在")

    pm = await db.get(models.Material, int(product_material_id))
    if pm is None:
        # R-0320：成品物料被删时拆解直接 500（与 assemble 同一处隐患）
        raise NotFoundError(f"成品物料不存在：{product_material_id}")
    serial_product = (pm.tracking_mode or "quantity") == "serial"
    ids = [int(x) for x in (asset_ids or [])]
    assets: list[models.InventoryAsset] = []
    if serial_product:
        if not ids:
            raise InvalidError("一物一码整机必须指定要拆的实物（逐台扫码/选择）")
        assets = list((await db.execute(
            select(models.InventoryAsset).where(models.InventoryAsset.id.in_(ids)).with_for_update()
        )).scalars().all())
        if len(assets) != len(ids):
            raise NotFoundError("拆解的整机中有不存在的资产")
        for a in assets:
            if int(a.material_id) != int(product_material_id):
                raise InvalidError(f"资产 {a.asset_code} 不是该整机")
            if a.status != ASSET_IN_STOCK:
                raise InvalidError(f"资产 {a.asset_code} 状态为 {a.status}，只能拆在库的整机")
            if a.warehouse_id is None or int(a.warehouse_id) != int(warehouse_id):
                raise InvalidError(f"资产 {a.asset_code} 不在本仓")
        qty = _q4(len(assets))
    else:
        # 数量记账的成品没有实物码（按批管理）：按数量拆，不存在「旧码留痕」这一层。
        qty = _q4(qty or 0)
        if qty <= 0:
            raise InvalidError("请填写拆解数量")
        await wmv.ensure_balance_rows(db, int(warehouse_id), [(int(product_material_id), None)])
        bal0 = await wmv.lock_balance(db, int(warehouse_id), int(product_material_id), None)
        if Decimal(str(bal0.qty)) < qty:
            raise InvalidError(f"整机库存不足：需 {qty:g}，现有 {Decimal(str(bal0.qty)):g}")
    order = models.AssemblyOrder(
        order_no=await allocate_no(db, "AS"),
        assembly_type="disassemble", warehouse_id=int(warehouse_id),
        product_material_id=int(product_material_id), qty=qty,
        status=ASSEMBLY_DRAFT, remark=remark,
    )
    db.add(order)
    await db.flush()

    # 2026-12-14：多台整机一起拆时归属也必须一致（子件要继承同一个归属）
    sc_id, cust_id = _ownership_of(assets, action="拆解")
    if serial_product:
        a_cost = _q2(sum((Decimal(str(a.unit_cost)) for a in assets), _ZERO))
    else:
        await wmv.ensure_balance_rows(db, int(warehouse_id), [(int(product_material_id), None)])
        bal0 = await wmv.lock_balance(db, int(warehouse_id), int(product_material_id), None)
        a_cost = _q2(wmv.avg_cost(bal0) * qty)
    for a in assets:
        a.status = ASSET_DISASSEMBLED
        a.parent_asset_id = None
        db.add(models.AssemblyLine(
            order_id=order.id, direction="out", material_id=int(product_material_id),
            asset_id=int(a.id), qty=_q4(1), unit_cost=_q6(a.unit_cost),
            amount=_q2(a.unit_cost),
        ))

    comp_cost_total = _ZERO
    for comp_id, qty_per in comps:
        need = _q4(Decimal(str(qty_per)) * qty)
        if need <= 0:
            continue
        mat = await db.get(models.Material, int(comp_id))
        if mat is None:
            raise NotFoundError(f"组件物料不存在：{comp_id}")
        serial = (mat.tracking_mode or "quantity") == "serial"
        if serial and need != int(need):
            raise InvalidError(f"组件「{mat.name}」是一物一码，产出数量必须是整数")

        await wmv.ensure_balance_rows(db, int(warehouse_id), [(int(comp_id), None)])
        bal = await wmv.lock_balance(db, int(warehouse_id), int(comp_id), None)
        # 单价优先级：人工填的 > 当前均价 > 最近入库价 > 0（后者只在前两者都缺时兜底，
        #   并且这种「必须人工填」的情况已在预检里拦过）
        manual = (component_prices or {}).get(int(comp_id))
        if manual is not None:
            unit = Decimal(str(manual))
        else:
            price, _src = await _component_unit_cost(
                db, material_id=int(comp_id), warehouse_id=int(warehouse_id),
            )
            if price is None:
                # 兜底：预检已要求填价，这里再拦一次 —— 静默按 0 会把整机成本凭空丢掉。
                raise InvalidError(f"零件「{mat.name}」没有历史单价（该仓无库存、也从未入库过），" "请先在预检窗口填写单价再拆解")
            unit = price
        amount = _q2(Decimal(str(unit)) * need)
        new_qty = _q4(Decimal(str(bal.qty)) + need)
        new_amount = _q2(Decimal(str(bal.amount)) + amount)
        bal.qty, bal.amount = new_qty, new_amount
        await wmv.write_move_doc(
            db, warehouse_id=int(warehouse_id), location_id=None, material_id=int(comp_id),
            biz_type="in_assemble", qty_delta=need, amount_delta=amount,
            unit_cost=_q6(unit), balance_qty=new_qty, balance_amount=new_amount,
            user_id=user_id, doc_type="assembly", doc_id=int(order.id), doc_no=order.order_no,
            remark=f"拆解 {order.order_no} 产出零件",
        )

        if serial:
            # 优先恢复这台整机身上挂着的原子件（保留码与追溯链）
            children = (await db.execute(
                select(models.InventoryAsset).where(
                    models.InventoryAsset.parent_asset_id.in_(ids),
                    models.InventoryAsset.material_id == int(comp_id),
                    models.InventoryAsset.status == ASSET_CONSUMED,
                ).with_for_update()
            )).scalars().all()
            restore = children[:int(need)]
            for ch in restore:
                old_cost = Decimal(str(ch.unit_cost))
                new_cost = _q6(unit)
                if old_cost != new_cost:
                    # 用户 2026-12-03：随行就市可以，但**必须在码上留痕** ——
                    # 否则同一个码拆前 100、拆后 120，两年后没人能解释为什么变了。
                    db.add(models.AssetCostChange(
                        asset_id=int(ch.id), old_cost=old_cost, new_cost=new_cost,
                        diff=new_cost - old_cost, source_type="disassembly",
                        source_id=int(order.id), source_no=order.order_no,
                        changed_by=user_id, note="拆解重估：按当前均价入账",
                    ))
                ch.status = ASSET_IN_STOCK
                ch.parent_asset_id = None
                ch.warehouse_id = int(warehouse_id)
                ch.location_id = None
                # 拆出来的子件继承整机归属；入库绑定快照同步，避免作废/再移交时回退到旧合同
                ch.contract_id = sc_id
                ch.customer_id = cust_id
                ch.allocated_supply_contract_id = sc_id
                ch.unit_cost = new_cost   # 按当前均价重估，差额进 cost_diff
                db.add(models.AssemblyLine(
                    order_id=order.id, direction="in", material_id=int(comp_id),
                    asset_id=int(ch.id), qty=_q4(1), unit_cost=_q6(unit), amount=_q2(unit),
                ))
            remain = int(need) - len(restore)
            if remain > 0:
                created = await asset_service.allocate_assets_for_inbound(
                    db, material_id=int(comp_id), warehouse_id=int(warehouse_id),
                    location_id=None, qty=Decimal(remain), unit_cost=Decimal(str(unit)),
                    doc_type="assembly", doc_id=int(order.id), doc_item_id=None,
                    supply_contract_id=sc_id, customer_id=cust_id,
                )
                for c in created:
                    db.add(models.AssemblyLine(
                        order_id=order.id, direction="in", material_id=int(comp_id),
                        asset_id=int(c.id), qty=_q4(1), unit_cost=_q6(unit), amount=_q2(unit),
                    ))
        else:
            db.add(models.AssemblyLine(
                order_id=order.id, direction="in", material_id=int(comp_id),
                asset_id=None, qty=need, unit_cost=_q6(unit), amount=amount,
            ))
        comp_cost_total += amount

    # 整机库存减少（按资产实际成本扣）
    await wmv.ensure_balance_rows(db, int(warehouse_id), [(int(product_material_id), None)])
    bal_a = await wmv.lock_balance(db, int(warehouse_id), int(product_material_id), None)
    deduct = _q2(min(Decimal(str(a_cost)), Decimal(str(bal_a.amount))))
    na_qty = _q4(Decimal(str(bal_a.qty)) - qty)
    na_amount = _q2(Decimal(str(bal_a.amount)) - deduct)
    bal_a.qty, bal_a.amount = na_qty, na_amount
    await wmv.write_move_doc(
        db, warehouse_id=int(warehouse_id), location_id=None, material_id=int(product_material_id),
        biz_type="out_assemble", qty_delta=-qty, amount_delta=-deduct,
        unit_cost=_q6(deduct / qty if qty else _ZERO), balance_qty=na_qty, balance_amount=na_amount,
        user_id=user_id, doc_type="assembly", doc_id=int(order.id), doc_no=order.order_no,
        remark=f"拆解 {order.order_no} 消耗整机 {int(qty)} 台",
    )

    order.status = ASSEMBLY_POSTED
    order.total_cost = _q2(a_cost)
    order.output_cost = _q2(comp_cost_total)
    # 差额 = 整机成本 − 零件成本：>0 拆亏，<0 拆赚（零件比整机贵）
    order.cost_diff_amount = _q2(a_cost - comp_cost_total)
    order.posted_by = user_id
    order.posted_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(order)
    return order

async def _component_unit_cost(
    db: AsyncSession, *, material_id: int, warehouse_id: int,
) -> tuple[Optional[Decimal], str]:
    """取组件单价与其来源：`(price, 'avg'|'last_inbound'|'none')`。

    **余额为 0 时 avg_cost 算不出单价**（金额/数量）——这时不能当 0，
    否则成本凭空消失；回退到该物料在本仓最近一笔入库单价，仍取不到才返回 None，
    交给人工填价（用户 2026-12-03 定调）。
    """
    await wmv.ensure_balance_rows(db, int(warehouse_id), [(int(material_id), None)])
    bal = await wmv.lock_balance(db, int(warehouse_id), int(material_id), None)
    unit = wmv.avg_cost(bal)
    if unit != 0:
        return Decimal(str(unit)), "avg"
    last_cost = await db.scalar(
        select(models.StockMove.unit_cost).where(
            models.StockMove.material_id == int(material_id),
            models.StockMove.warehouse_id == int(warehouse_id),
            models.StockMove.qty_delta > 0,
        ).order_by(models.StockMove.id.desc()).limit(1)
    )
    if last_cost:
        return Decimal(str(last_cost)), "last_inbound"
    return None, "none"


async def preview_disassembly(
    db: AsyncSession, *,
    warehouse_id: int, product_material_id: int,
    asset_ids: Optional[Sequence[int]] = None, qty: Optional[Decimal] = None,
) -> dict:
    """拆解预检（R-0291 P4）：列出每个零件的用量与单价来源，算**未分摊成本**。

    为什么不直接按 0 摊：多个零件同时查不到单价时，「怎么分」没有客观依据；
    只有一个缺口时才自动把未分摊成本摊给它（这是唯一确定的分法），
    多个缺口一律交人工填价。
    """
    comps = await _direct_components(db, product_material_id)
    if not comps:
        raise InvalidError("该物料没有套装组成（BOM），无法拆解")
    pm = await db.get(models.Material, int(product_material_id))
    if pm is None:
        raise NotFoundError("整机物料不存在")
    serial_product = (pm.tracking_mode or "quantity") == "serial"

    if serial_product:
        ids = [int(x) for x in (asset_ids or [])]
        if not ids:
            raise InvalidError("一物一码整机必须指定要拆的实物")
        assets = (await db.execute(
            select(models.InventoryAsset).where(models.InventoryAsset.id.in_(ids))
        )).scalars().all()
        if len(assets) != len(ids):
            raise NotFoundError("拆解的整机中有不存在的资产")
        total_cost = _q2(sum((Decimal(str(a.unit_cost)) for a in assets), _ZERO))
        n = _q4(len(assets))
    else:
        n = _q4(qty or 0)
        if n <= 0:
            raise InvalidError("请填写拆解数量")
        await wmv.ensure_balance_rows(db, int(warehouse_id), [(int(product_material_id), None)])
        bal0 = await wmv.lock_balance(db, int(warehouse_id), int(product_material_id), None)
        if Decimal(str(bal0.qty)) < n:
            raise InvalidError(f"整机库存不足：需 {n:g}，现有 {Decimal(str(bal0.qty)):g}")
        total_cost = _q2(wmv.avg_cost(bal0) * n)

    rows = []
    allocated = _ZERO
    missing: list[dict] = []
    for comp_id, qty_per in comps:
        need = _q4(Decimal(str(qty_per)) * n)
        if need <= 0:
            continue
        mat = await db.get(models.Material, int(comp_id))
        price, src = await _component_unit_cost(
            db, material_id=int(comp_id), warehouse_id=int(warehouse_id),
        )
        amount = _q2(price * need) if price is not None else None
        if amount is not None:
            allocated += amount
        row = {
            "material_id": int(comp_id),
            "material_name": mat.name if mat else None,
            "material_code": mat.code if mat else None,
            "unit": mat.unit if mat else None,
            "is_serial": bool(mat and (mat.tracking_mode or "quantity") == "serial"),
            "qty_per": float(qty_per), "need": float(need),
            "unit_cost": float(price) if price is not None else None,
            "price_source": src,
            "amount": float(amount) if amount is not None else None,
        }
        rows.append(row)
        if price is None:
            missing.append(row)

    unallocated = _q2(total_cost - allocated)
    # 只有一个缺口 ⇒ 未分摊成本全摊给它（唯一确定的分法），前端预填、可改
    if len(missing) == 1 and missing[0]["need"] > 0:
        suggested = _q6(unallocated / Decimal(str(missing[0]["need"])))
        missing[0]["suggested_unit_cost"] = float(suggested)

    return {
        "product_material_id": int(product_material_id),
        "product_name": pm.name, "qty": float(n),
        "total_cost": float(total_cost),
        "allocated": float(allocated),
        "unallocated": float(unallocated),
        "components": rows,
        "missing_count": len(missing),
    }


async def availability(db: AsyncSession, *, warehouse_id: int) -> dict:
    """组装/拆解弹窗的「候选 + 可做几台」（用户 2026-12-10：只列能做的，并给出数量）。

    **口径必须与真正执行的动作一致**，否则数字一提交就翻脸：

    * 组装 —— 只做**一层**直接子件（`assemble` 不递归、不现做中间层）：
      `can = min over 直接子件 floor(该仓余额 / 每台用量)`。
      注意与 `/warehouse/kits` 的「可配 N 套」**不同**（后者递归、允许中间层现做，
      用在这里会让人以为能组 40 台、实际缺半成品）——所以这里不复用那个口径。
      半成品子件只有**已存在于本仓**的才计入（`has_bom` 标出来，提示「需先组出中间层」）。
    * 拆解 —— 一物一码整机按**该仓在库码数**；数量记账的按该仓余额取整。
      跨仓的码一律不计（`disassemble` 硬校验「资产不在本仓」）。

    返回**全部**有 BOM 的整机（`can_qty` 可能为 0）：前端只显示 >0 的，
    0 的那些用来解释「为什么没有可选项」（瓶颈物料）。
    """
    edges = await warehouse_bom.active_edges(db)
    product_ids = [int(p) for p, kids in edges.items() if kids]
    if not product_ids:
        return {"warehouse_id": int(warehouse_id), "assemble": [], "disassemble": []}

    stock = await warehouse_bom.warehouse_stock(db, int(warehouse_id))
    comp_ids = {int(c) for kids in edges.values() for c, _ in kids}
    mats = await warehouse_bom.material_map(db, set(product_ids) | comp_ids)

    # 一物一码整机：按「本仓 + 在库」逐台计数
    counted = (await db.execute(
        select(models.InventoryAsset.material_id, func.count())
        .where(models.InventoryAsset.warehouse_id == int(warehouse_id))
        .where(models.InventoryAsset.status == ASSET_IN_STOCK)
        .where(models.InventoryAsset.material_id.in_(product_ids))
        .group_by(models.InventoryAsset.material_id)
    )).all()
    asset_count = {int(mid): int(n) for mid, n in counted}

    assemble: list[dict] = []
    disassemble: list[dict] = []
    for pid in product_ids:
        kids = edges.get(pid) or []
        mat = mats.get(pid)
        code = (mat.code if mat else None)
        name = (mat.name if mat else None)
        mode = ((mat.tracking_mode if mat else None) or "quantity")

        # ---- 组装：一层直接子件的最小可组台数 ----
        worst_ratio = None
        worst: Optional[dict] = None
        for cid, qp in kids:
            per = qp if qp and qp > 0 else Decimal("1")   # 防御 BOM 里的 0 用量（除零）
            have = stock.get(int(cid), Decimal("0"))
            ratio = have / per
            if worst_ratio is None or ratio < worst_ratio:
                worst_ratio = ratio
                cm = mats.get(int(cid))
                worst = {
                    "material_id": int(cid),
                    "material_code": (cm.code if cm else None),
                    "material_name": (cm.name if cm else None),
                    "need_per": float(qp),
                    "stock": float(have),
                    "has_bom": bool(edges.get(int(cid))),
                }
        can_make = int(warehouse_bom.floor_or_exact(worst_ratio)) if worst_ratio is not None else 0
        assemble.append({
            "material_id": int(pid),
            "material_code": code,
            "material_name": name,
            "tracking_mode": mode,
            "can_qty": max(can_make, 0),
            "in_stock": float(stock.get(int(pid), Decimal("0"))),
            "bottleneck": worst,
        })

        # ---- 拆解：本仓在库码数 / 数量余额 ----
        if mode == "serial":
            can_take = asset_count.get(int(pid), 0)
        else:
            can_take = int(warehouse_bom.floor_or_exact(stock.get(int(pid), Decimal("0"))))
        disassemble.append({
            "material_id": int(pid),
            "material_code": code,
            "material_name": name,
            "tracking_mode": mode,
            "can_qty": max(can_take, 0),
            "in_stock": float(stock.get(int(pid), Decimal("0"))),
            "bottleneck": None,
        })

    assemble.sort(key=lambda r: (-r["can_qty"], r["material_code"] or ""))
    disassemble.sort(key=lambda r: (-r["can_qty"], r["material_code"] or ""))
    return {"warehouse_id": int(warehouse_id), "assemble": assemble, "disassemble": disassemble}
