"""采购合同管理：合同/明细 CRUD、下单、到货跟踪、支付管理、数量调整、计价管理。"""
from decimal import Decimal

# R-0320：Decimal 与 float 直接比较会让 mypy 推断退化，也违反金额精度纪律（§⑱）
_EPS = Decimal("1e-9")
from typing import List, Optional
from fastapi import APIRouter, HTTPException
from sqlalchemy import case, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas, money
from ..contract_rules import contracts_downstream_map, item_edit_state
from ..helpers import fill_creator, orm_columns, require_warehouse
from ..money import r2
from ..rounding import _exact_total, display_line_amount
# ⚠️ 刻意**不再**引入 _cate_key / _sync_import_categories：采购已取消四级分类，
#    导入去重口径收紧为「仅 material_id」，也不再同步分类主数据。
#    这两个函数在 supply.py 中原样保留，供货侧照常使用。

router = APIRouter(tags=["采购合同管理"])


async def _assert_supplier_source_warehouse(db, warehouse_id: int, supplier_id: Optional[int],
                                            *, field: str = "供应商发货仓"):
    """源仓必须是**本合同供应商**名下的仓（v4 采购发出量台账的承载体）。

    为什么必须拦（2026-11-28 复核）：前端把候选收窄到该供应商的仓，但后端此前对
    `from_warehouse_id` 完全不校验 ⇒ 直连 API 可传我方仓或**别家供应商**的仓：
    前者会让"采购发出"记到我方账上（自买自卖），后者把采购量记到无关供应商名下。
    两者都不会触发任何库存异常（移动单只要求源仓 owner_type=supplier），只能在这里拦。
    """
    wh = await require_warehouse(db, warehouse_id, field=field)
    if supplier_id is None or wh.owner_type != "supplier" \
            or int(wh.owner_supplier_id or 0) != int(supplier_id):
        raise HTTPException(
            status_code=400,
            detail=f"{field}必须是本合同供应商名下的仓（当前选的是「{wh.name}」）",
        )
    return wh


# 「下单候选采购明细上下文校验」开关已下沉到 app/feature_flags.py（2026-12-06）：
# 判定被 lifespan（启动日志）与 pur_contract（业务分支）共用，留在路由层会让
# 基础设施反向依赖 HTTP 层。此处**不再定义、也不再再导出**，消费方直接 import 叶子模块。


# 不允许再被联动下单的采购合同状态（models.PurchaseContract.status: draft/active/completed/closed）。
# 说明：draft **刻意保留**——现实流程中常有「合同刚录入就要下单」的情况，排除它会误伤。
_CLOSED_CONTRACT_STATUSES = ("completed", "closed")


async def _applied_pending_purchase(db: AsyncSession, cid: int) -> tuple[float, float]:
    """本合同「已请款（净额口径）+ 待抵扣」（R-0203，与供货侧 ``_applied_pending_supply`` 完全对称）。

    已请款 = Σ普通(含税 − 本笔抵扣) + Σ无项目请款(全额)；待抵扣 = Σ无项目 − Σ已抵扣。
    无抵扣记录的老合同两式结果与旧口径完全一致（历史显示零漂移）。
    """
    ded_sub = (
        select(
            models.PurchasePricingDeduction.pricing_apply_id.label("pid"),
            func.coalesce(func.sum(models.PurchasePricingDeduction.amount), 0).label("ded"),
        )
        .group_by(models.PurchasePricingDeduction.pricing_apply_id)
        .subquery()
    )
    applied = await db.scalar(
        select(
            func.coalesce(
                func.sum(
                    case(
                        (models.PurchasePricingApply.is_lump_sum.is_(True), models.PurchasePricingApply.amount_with_tax),
                        else_=models.PurchasePricingApply.amount_with_tax - func.coalesce(ded_sub.c.ded, 0),
                    )
                ),
                0,
            )
        )
        .select_from(models.PurchasePricingApply)
        .outerjoin(ded_sub, ded_sub.c.pid == models.PurchasePricingApply.id)
        .where(models.PurchasePricingApply.contract_id == cid,
               models.PurchasePricingApply.voided_at.is_(None))  # B4-02：作废申请不计入已请款
    )
    lump_total = await db.scalar(
        select(func.coalesce(func.sum(models.PurchasePricingApply.amount_with_tax), 0))
        .where(models.PurchasePricingApply.contract_id == cid,
               models.PurchasePricingApply.is_lump_sum.is_(True),
               models.PurchasePricingApply.voided_at.is_(None))  # R-0239 V4：作废行不算数
    )
    deducted = await db.scalar(
        select(func.coalesce(func.sum(models.PurchasePricingDeduction.amount), 0))
        .join(models.PurchasePricingApply, models.PurchasePricingApply.id == models.PurchasePricingDeduction.pricing_apply_id)
        .where(models.PurchasePricingApply.contract_id == cid,
               models.PurchasePricingApply.voided_at.is_(None))
    )
    return float(applied or 0), max(0.0, float(lump_total or 0) - float(deducted or 0))


async def fill_purchase_pricing_deductions(db: AsyncSession, reads, cid: int | None = None, by_apply: dict | None = None) -> None:
    """批量回填采购计价申请记录的抵扣字段（R-0203，与供货侧 ``fill_pricing_deductions`` 对称）。

    - ``deducted_amount``：本笔作为**抵扣方**（普通申请）抵掉的金额；
    - ``lump_deducted_amount``：本笔作为**被核销方**（无项目请款）累计被抵金额；
    - ``pending_deduct_amount``：合同级待抵扣余额（同一合同下各行相同；``cid`` 传入才算）。

    落库前的历史记录无抵扣行 ⇒ 三个字段均为 0.0，前端据此正常展示（不反推）。

    Args:
        by_apply: 调用方已算好的「本页 id → 本笔抵扣额」映射（``list_purchase_pricing_applies``
            为算净额待付款已查过一次，传入以免重复聚合）；缺省则本函数自查。
    """
    if not reads:
        return
    if by_apply is None:
        by_apply = dict((await db.execute(
            select(
                models.PurchasePricingDeduction.pricing_apply_id,
                func.coalesce(func.sum(models.PurchasePricingDeduction.amount), 0),
            )
            .where(models.PurchasePricingDeduction.pricing_apply_id.in_([r.id for r in reads]))
            .group_by(models.PurchasePricingDeduction.pricing_apply_id)
        )).all())
    lump_ids = [r.id for r in reads if r.is_lump_sum]
    by_lump: dict = {}
    if lump_ids:
        by_lump = dict((await db.execute(
            select(
                models.PurchasePricingDeduction.lump_pricing_apply_id,
                func.coalesce(func.sum(models.PurchasePricingDeduction.amount), 0),
            )
            .where(models.PurchasePricingDeduction.lump_pricing_apply_id.in_(lump_ids))
            .group_by(models.PurchasePricingDeduction.lump_pricing_apply_id)
        )).all())
    pending = (await _applied_pending_purchase(db, cid))[1] if cid is not None else None
    for r in reads:
        r.deducted_amount = r2(float(by_apply.get(r.id, 0) or 0))
        r.lump_deducted_amount = r2(float(by_lump.get(r.id, 0) or 0))
        if pending is not None:
            r.pending_deduct_amount = r2(pending)


async def build_purchase_contract_read(
    db: AsyncSession,
    contract: models.PurchaseContract,
    *,
    has_downstream: Optional[bool] = None,
) -> schemas.PurchaseContractRead:
    items = (
        await db.execute(select(models.PurchaseItem).where(
            models.PurchaseItem.contract_id == contract.id,
            models.PurchaseItem.deleted_at.is_(None),  # 0097：软删行不出现在合同详情
        ))
    ).scalars().all()
    mat_ids = {i.material_id for i in items}
    mats = (
        {m.id: m for m in (await db.execute(select(models.Material).where(models.Material.id.in_(mat_ids)))).scalars().all()}
        if mat_ids else {}
    )
    item_reads: List[schemas.PurchaseItemRead] = []
    ordered_amount = Decimal(0)
    priced_amount = Decimal(0)
    # 编辑边界（P3/R-0231）：与供货侧同构 —— 合同级「有无下游」（列表可预取传入）+ 明细级匹配引用。
    if has_downstream is None:
        has_downstream = (await contracts_downstream_map(
            db, side="purchase", contract_ids=[contract.id]
        )).get(contract.id, False)
    for it in items:
        # 已下单金额（采购侧「已下单」取 ordered_qty）/ 已计价金额（priced_qty），均含税
        ordered_amount += (it.ordered_qty or 0) * it.unit_price * (1 + it.tax_rate)
        priced_amount += (it.priced_qty or 0) * it.unit_price * (1 + it.tax_rate)
        ir = schemas.PurchaseItemRead.model_validate(it)
        ir.edit_state = item_edit_state(
            side="purchase", item=it, contract_status=contract.status,
        )
        ir.material_code = mats[it.material_id].code if it.material_id in mats else None
        ir.material_brand = mats[it.material_id].brand if it.material_id in mats else None
        # 明细展示金额 = line_amount + rounding_adj（尾差补差，A-1 形态 2）
        ir.line_amount = display_line_amount(it)
        # 采购已取消四级分类：此处不再回填 cate1~4（供货 build_supply_contract_read 仍保留回填逻辑）
        item_reads.append(ir)
    # 一次性回填 created_by → creator（username），供前端展示「创建人」
    await fill_creator(db, item_reads)
    # 已付款金额 = Σ 付款记录 amount（含税，实际付款）
    paid_amount = await db.scalar(
        select(func.coalesce(func.sum(models.PurchasePayment.amount), 0.0)).where(
            models.PurchasePayment.contract_id == contract.id,
            models.PurchasePayment.voided_at.is_(None),  # R-0239 V4：作废行不算数
        )
    ) or 0.0
    # 已申请金额 + 待抵扣（净额入账口径，R-0203，与供货侧同一出处同式）
    applied_amount, pending_deduct = await _applied_pending_purchase(db, contract.id)
    sup = await db.get(models.Supplier, contract.supplier_id)
    return schemas.PurchaseContractRead(
        **orm_columns(contract),
        items=item_reads,
        total_amount=float(_exact_total(items)),  # 合同总额 = round(Σ精确,2)（HALF_UP），A-1 形态 2
        ordered_amount=r2(ordered_amount),
        priced_amount=r2(priced_amount),
        applied_amount=r2(applied_amount),
        paid_amount=r2(paid_amount),
        pending_deduct_amount=r2(pending_deduct),
        supplier_name=sup.name if sup else None,
        has_downstream=has_downstream,
    )



# 🔴 子路由聚合在 `app/main.py`（2026-12-06 导入环修复）。
#    本文件一度在**底部** `from . import pur_*` 再 include：子模块顶部又从本文件取
#    `_assert_supplier_source_warehouse` 等 ⇒ 形成「父 → 子」+「子 → 父」的环。
#    `main.py` 恰好父先子后，所以现网不炸；但任何「先 import 子模块」的调用
#    （测试 / 脚本 / 冷启动）都会 `AttributeError: partially initialized module`。
#    ⇒ 聚合权收归应用入口，本文件只保留自身路由与共享 helper，**别再在底部 include**。
