"""/supply-contracts · 计价申请（R-0341：从 sup_collection.py 按域拆出）。"""

from datetime import datetime
from decimal import Decimal

# R-0320：Decimal 与 float 直接比较会让 mypy 推断退化，也违反金额精度纪律（§⑱）
from typing import List
from fastapi import APIRouter, Depends, HTTPException, File, UploadFile, Query, Response
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import get_db
from .. import models, schemas, number_checks
from ..doc_void import mark_voided, revert_accum
from ..contract_acl import make_contract_dep
from ..helpers import fill_creator, paginate, read_import_excel
from ..money import r2, r4
from ..rounding import _exact_total
from ..number_checks import supply_pricing_guard, supply_collection_guard, lock_contract_money

from .supply import (
    _is_dedup_violation, build_pricing_import_result,
)


from .supply import _applied_pending_supply

router = APIRouter(prefix="/supply-contracts", tags=["供货合同管理"])


async def fill_pricing_deductions(db: AsyncSession, reads, cid: int | None = None, by_apply: dict | None = None) -> None:
    """批量回填计价申请记录的抵扣字段（R-0203，``fill_creator`` 同款模式，无 N+1）。

    - ``deducted_amount``：本笔作为**抵扣方**（普通申请）抵掉的金额；
    - ``lump_deducted_amount``：本笔作为**被核销方**（无项目请款）累计被抵金额；
    - ``pending_deduct_amount``：合同级待抵扣余额（同一合同下各行相同；``cid`` 传入才算）。

    落库前的历史记录无抵扣行 ⇒ 三个字段均为 0.0，前端据此正常展示（不反推）。

    Args:
        by_apply: 调用方已算好的「本页 id → 本笔抵扣额」映射。``list_pricing_applies``
            为算**净额待收款**已对本页 id 查过一次 GROUP BY，传入以免重复聚合；
            缺省（如其他调用方）时本函数自查。
    """
    if not reads:
        return
    if by_apply is None:
        by_apply = dict((await db.execute(
            select(
                models.SupplyPricingDeduction.pricing_apply_id,
                func.coalesce(func.sum(models.SupplyPricingDeduction.amount), 0),
            )
            .where(models.SupplyPricingDeduction.pricing_apply_id.in_([r.id for r in reads]))
            .group_by(models.SupplyPricingDeduction.pricing_apply_id)
        )).all())
    lump_ids = [r.id for r in reads if r.is_lump_sum]
    by_lump: dict = {}
    if lump_ids:
        by_lump = dict((await db.execute(
            select(
                models.SupplyPricingDeduction.lump_pricing_apply_id,
                func.coalesce(func.sum(models.SupplyPricingDeduction.amount), 0),
            )
            .where(models.SupplyPricingDeduction.lump_pricing_apply_id.in_(lump_ids))
            .group_by(models.SupplyPricingDeduction.lump_pricing_apply_id)
        )).all())
    pending = (await _applied_pending_supply(db, cid))[1] if cid is not None else None
    for r in reads:
        r.deducted_amount = r2(float(by_apply.get(r.id, 0) or 0))
        r.lump_deducted_amount = r2(float(by_lump.get(r.id, 0) or 0))
        if pending is not None:
            r.pending_deduct_amount = r2(pending)


@router.post("/{cid}/pricing-applies/{paid}/void", response_model=schemas.PricingApplyRead,
             summary="作废计价申请（按 items 逐行回退 priced_qty）")
async def void_pricing_apply(
    cid: int,
    paid: int,
    payload: schemas.VoidRequest,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(make_contract_dep("supply:write")),
):
    """**作废**一张计价申请（R-0239）。

    回退对象在 `items` JSONB 里（每行 `item_id` + `qty`），**逐行**扣 `priced_qty` ——
    与收款按 shares 回退同一个道理：整笔减到某一行会算错单行余额。
    整笔请款（`is_lump_sum`）不挂明细、创建时也没累加 `priced_qty` ⇒ 无需回退。

    ⚠️ 计价申请**没有单号列**（不参与编号分配）⇒ 不走 `void_no`，只置 `voided_at`。
    守卫：已被未作废的收款单引用 ⇒ 拒绝（先作废收款）。
    """
    contract = await db.get(models.SupplyContract, cid)
    if not contract:
        raise HTTPException(status_code=404, detail="供货合同不存在")
    p = await db.scalar(
        select(models.PricingApply).where(
            models.PricingApply.id == paid, models.PricingApply.contract_id == cid
        ).with_for_update()
    )
    if not p:
        raise HTTPException(status_code=404, detail="记录不存在")
    if p.voided_at is not None:  # 幂等：不再回退
        return schemas.PricingApplyRead.model_validate(p)

    col = await db.scalar(
        select(func.count(models.SupplyCollection.id)).where(
            models.SupplyCollection.pricing_apply_id == paid,
            models.SupplyCollection.voided_at.is_(None),
        )
    )
    if col:
        raise HTTPException(
            status_code=400,
            detail="该计价申请仍有未作废的收款单引用，请先作废对应收款",
        )
    # B4-03：作废整笔请款前，须先作废抵扣它的普通申请（否则抵扣池与已抵扣额失衡）
    if p.is_lump_sum:
        used = await db.scalar(
            select(func.count(models.SupplyPricingDeduction.id))
            .select_from(models.SupplyPricingDeduction)
            .join(models.PricingApply,
                  models.PricingApply.id == models.SupplyPricingDeduction.pricing_apply_id)
            .where(models.SupplyPricingDeduction.lump_pricing_apply_id == paid,
                   models.PricingApply.voided_at.is_(None))
        )
        if used:
            raise HTTPException(
                status_code=400,
                detail="该无项目请款已被其他计价申请抵扣，请先作废对应抵扣方申请",
            )
    # B4-03：作废后释放本笔作为抵扣方占用的额度（删除其抵扣行，后续申请不再被它挡住）
    await db.execute(
        delete(models.SupplyPricingDeduction)
        .where(models.SupplyPricingDeduction.pricing_apply_id == paid)
    )

    for it in (p.items or []):
        if not isinstance(it, dict):
            continue
        iid = it.get("item_id")
        qty = it.get("qty") or 0
        if iid and abs(float(qty)) > 1e-9:
            await revert_accum(
                db, table="supply_items", column="priced_qty",
                item_id=int(iid), delta=float(qty), label="作废计价申请",
            )
    await mark_voided(db, p, None,
                      reason=payload.reason, actor_id=current_user.id)
    await db.commit()
    await db.refresh(p)
    return schemas.PricingApplyRead.model_validate(p)


@router.post("/{cid}/pricing-applies", response_model=schemas.PricingApplyRead, summary="提交计价申请")
async def create_pricing_apply(
    cid: int,
    payload: schemas.PricingApplyCreate,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(make_contract_dep("supply:write")),
):
    contract = await db.get(models.SupplyContract, cid)
    if not contract:
        raise HTTPException(status_code=404, detail="供货合同不存在")
    # 🔴 2026-10-28 审计 B6 的逻辑收口：合同级资金互斥，必须在**任何**校验读取之前。
    #    本端点算的是 pricing_applies 的 SUM，锁的却是 supply_items —— 靠「锁哪张表」维持
    #    正确性是约定，不是机制；换成命名锁后，语句顺序/表选择都不再影响正确性。
    await lock_contract_money(db, "supply", cid)
    # 期数唯一性（需求 2）：同一合同下不允许重复提交相同计价期数。
    # 普通计价申请与「无具体项目请款」都受此约束（走同一个接口）。
    if await db.scalar(
        select(models.PricingApply.id).where(
            models.PricingApply.contract_id == cid,
            models.PricingApply.period == payload.period,
        )
    ):
        raise HTTPException(status_code=400, detail=f"计价期数「{payload.period}」已存在，不能重复提交")
    # ⚠️ 行锁（SELECT ... FOR UPDATE）：下方按 supply_items.priced_qty 累计列做
    #    「读余量 → supply_pricing_guard 校验 → UPDATE 原子累加」，不加锁时两个并发
    #    计价申请会读到同一 priced_qty 双双通过校验，最终 priced_qty > planned_qty，
    #    破坏 number_checks 声明的不变量。锁住本合同全部明细行（与 create_collection
    #    :1531 同款做法），使同一合同的并发计价串行化。
    items = (await db.execute(
        select(models.SupplyItem).where(
            models.SupplyItem.contract_id == cid,
            # 0097：软删行不进计价 item_map（不可给已删明细计价）；锁面同步缩小。
            models.SupplyItem.deleted_at.is_(None),
        ).with_for_update()
    )).scalars().all()
    item_map = {it.id: it for it in items}
    # 🔴 顺序契约（2026-10-28 审计 B6）：`_applied_pending_supply` 读的是
    #    pricing_applies / supply_pricing_deductions —— **和上面锁住的 supply_items 不是同一张表**。
    #    它之所以正确，是因为「**先拿合同级行锁，再查 pending**」：锁把同合同的并发申请串行化，
    #    后进来的一方读到的是前一方**已提交**的新快照（READ COMMITTED 每条语句取新快照）。
    #    ⇒ 这段查询**不得**上移到 `with_for_update()` 之前。上移即重开「两条申请各自读到
    #      同一份未请款余额」的竞态（两个 guard 双双通过 ⇒ 合同被请超），
    #      而且**没有任何现有测试会红**。
    #    结构守卫：tests/api/test_concurrency_guards_structural.py::test_pricing_pending_read_happens_after_lock
    #
    # 已请款合计（净额口径，R-0203）：Σ普通(含税−本笔抵扣) + Σ无项目全额。
    # 用于「未请款金额」校验——无具体项目请款不得超过该余额；普通申请的
    # 「含税−抵扣」净额同样不得超过该余额（防合同总额被两条流请超）。
    # 合同含税总额口径与 supply_collection_guard 一致（round(Σ精确,2)，HALF_UP）。
    applied, pending_deduct = await _applied_pending_supply(db, cid)
    contract_total = _exact_total(items)  # 合同含税总额
    unrequested = float(contract_total) - applied  # 未请款金额

    if payload.is_lump_sum:
        # 无具体项目请款（整笔请款）：只填一个含税金额，不挂任何明细。
        if payload.amount_with_tax is None or payload.amount_with_tax <= 1e-9:
            raise HTTPException(status_code=400, detail="请填写请款金额（含税）")
        if payload.amount_with_tax > unrequested + 1e-9:
            raise HTTPException(
                status_code=400,
                detail=f"请款金额（含税）{r2(payload.amount_with_tax)} 超过该合同未请款金额"
                       f"{r2(unrequested)}，无法提交",
            )
        # 不含税金额按合同税率反推：整笔请款无明细，无法精确拆分税额，统一按合同税率。
        # ⚠️ 全程 Decimal：amt_tax 先转 Decimal，再与 Decimal(rate) 做除法，避免
        #    「float / Decimal」TypeError（r2 返回 float，若 rate 用 Decimal 会 500），
        #    同时规避 float 除法精度丢失；落库前最后一步才 r2 归一为 float。
        amt_tax = Decimal(str(payload.amount_with_tax))
        rate = Decimal(str(contract.tax_rate or 0))
        amt_no_tax = (amt_tax / (1 + rate)) if rate > 0 else amt_tax
        rec = models.PricingApply(
            contract_id=cid, period=payload.period, apply_date=payload.apply_date,
            count=0, amount_no_tax=r2(amt_no_tax), amount_with_tax=r2(amt_tax),
            items=[], is_lump_sum=True, created_by=current_user.id,
        )
        db.add(rec)
        # 🔴 审计 P5 A-2（2026-10-03）：上面的期数判重是**先查后插** ⇒ 并发可插重复期数。
        #   迁移 0071 加了 `uq_pricing_applies_period ((contract_id, period))` 兜底
        #   ⇒ 这里把冲突翻成 **409**（可重试），并按约束名甄别（避免把别的约束误报成「期数重复」）。
        try:
            await db.commit()
        except IntegrityError as e:
            await db.rollback()
            if _is_dedup_violation(e):
                raise HTTPException(
                    409,
                    f"计价期数「{payload.period}」已被并发提交占用，请刷新后查看",
                ) from e
            raise
        await db.refresh(rec)
        ret = schemas.PricingApplyRead.model_validate(rec)
        ret.deducted_amount = 0.0
        ret.lump_deducted_amount = 0.0
        ret.pending_deduct_amount = r2((await _applied_pending_supply(db, cid))[1])
        return ret

    # 普通计价申请：数字逻辑关系检查：计价数量累计不得超过各明细未计价数量
    await supply_pricing_guard(db, cid, payload.rows)
    detail, sum_no_tax, sum_with_tax, count = [], Decimal(0), Decimal(0), 0
    for r in payload.rows:
        it = item_map.get(r.item_id)
        if it is None:
            raise HTTPException(status_code=400, detail=f"明细行 item_id={r.item_id} 不属于本合同或不存在")
        qty = r4(r.qty)
        if abs(qty) <= 1e-9:
            continue
        amt = (it.unit_price or Decimal(0)) * Decimal(str(qty))
        sum_no_tax += amt
        sum_with_tax += amt * (1 + (it.tax_rate or Decimal(0)))
        count += 1
        detail.append({
            "item_id": it.id, "name": it.name, "spec": it.spec,
            "unit_price": float(it.unit_price or 0), "qty": qty, "amount": r2(amt),
        })
        # 原子累加「已计价数量」（提交本次申请数量 → 累加到已计价数量）
        await db.execute(
            text("UPDATE supply_items SET priced_qty = round(CAST(coalesce(priced_qty,0) + :q AS NUMERIC), 4) WHERE id = :iid"),
            {"q": qty, "iid": it.id},
        )
    if count == 0:
        raise HTTPException(status_code=400, detail="没有可申请的明细（本次申请数量均为0）")
    # ---- 抵扣无项目请款（R-0203）：两条校验 + FIFO 分配 ----
    # ① 0 ≤ d ≤ min(待抵扣, 本笔含税申请额)（schema 已保 ge=0，这里防业务越界）；
    # ② 净额 = 含税 − 抵扣 ≤ 未请款余额 ⇒ 合同总额永不被两条请款流合谋请超
    #    （数学保证：剩余清单 − 池剩 = 未请款余额 ≥ 0 ⇒ 最后一步必能吞下整个池，
    #     抵光之时恰好请满；论证见 R-0203）。
    d = Decimal(str(payload.deduct_amount or 0))
    cap = min(Decimal(str(pending_deduct)), sum_with_tax)
    if float(d) > float(cap) + 0.001:
        raise HTTPException(
            status_code=400,
            detail=f"本次抵扣金额 {r2(float(d))} 超过可抵上限 {r2(float(cap))}"
                   f"（待抵扣 {r2(pending_deduct)} 与本次含税申请额 {r2(float(sum_with_tax))} 的较小者）",
        )
    net = sum_with_tax - d
    if float(net) > unrequested + 0.001:
        raise HTTPException(
            status_code=400,
            detail=f"本次实际申请金额（含税 {r2(float(sum_with_tax))} − 抵扣 {r2(float(d))} = "
                   f"{r2(float(net))}）超过该合同未请款金额 {r2(unrequested)}，无法提交",
        )
    rec = models.PricingApply(
        contract_id=cid, period=payload.period, apply_date=payload.apply_date,
        count=count, amount_no_tax=r2(sum_no_tax), amount_with_tax=r2(sum_with_tax),
        items=detail, is_lump_sum=False, created_by=current_user.id,
    )
    db.add(rec)
    await db.flush()  # 拿 rec.id 供抵扣行外键（R-0203）
    if d > Decimal("0.001"):
        # FIFO：按无项目请款 id 升序消化本次抵扣额（可跨多笔，Σ == d 由校验①保证可分完）
        # B4-03：选池排除作废整笔请款；已占用额只统计「抵扣方未作废」的抵扣行（与 deducted 同口径）。
        lumps = (await db.execute(
            select(models.PricingApply)
            .where(models.PricingApply.contract_id == cid, models.PricingApply.is_lump_sum.is_(True),
                   models.PricingApply.voided_at.is_(None))
            .order_by(models.PricingApply.id)
        )).scalars().all()
        taken: dict = {}
        if lumps:
            taken = {
                r[0]: float(r[1])
                for r in (await db.execute(
                    select(
                        models.SupplyPricingDeduction.lump_pricing_apply_id,
                        func.coalesce(func.sum(models.SupplyPricingDeduction.amount), 0),
                    )
                    .join(models.PricingApply,
                          models.PricingApply.id == models.SupplyPricingDeduction.pricing_apply_id)
                    .where(models.SupplyPricingDeduction.lump_pricing_apply_id.in_([lump.id for lump in lumps]),
                           models.PricingApply.voided_at.is_(None))
                    .group_by(models.SupplyPricingDeduction.lump_pricing_apply_id)
                )).all()
            }
        remaining = d
        for lump in lumps:
            if remaining <= Decimal("0.001"):
                break
            avail = Decimal(str(lump.amount_with_tax)) - Decimal(str(taken.get(lump.id, 0.0)))
            take = min(remaining, avail)
            if take > Decimal("0.001"):
                db.add(models.SupplyPricingDeduction(
                    pricing_apply_id=rec.id, lump_pricing_apply_id=lump.id, amount=r2(float(take)),
                ))
                remaining -= take
        if remaining > Decimal("0.001"):
            # 理论不可达（①已卡 d ≤ Σavail）；防御性失败 ⇒ 整体回滚，不写半截账
            raise HTTPException(status_code=500, detail="抵扣分配未完成（数据不一致），已回滚")
    await db.commit()
    await db.refresh(rec)
    ret = schemas.PricingApplyRead.model_validate(rec)
    ret.deducted_amount = r2(float(d))
    ret.lump_deducted_amount = 0.0
    ret.pending_deduct_amount = r2((await _applied_pending_supply(db, cid))[1])
    return ret


@router.post("/{cid}/pricing-applies/import-excel",
             response_model=schemas.PricingApplyImportResult,
             dependencies=[Depends(make_contract_dep("supply:read"))],
             summary="解析计价申请 Excel（回填界面，不落库）")
async def parse_pricing_apply_excel(
    cid: int,
    file_obj: UploadFile = File(..., alias="file"),
    db: AsyncSession = Depends(get_db),
):
    """解析「计价申请」导入 Excel，返回可回填到页面输入框的「本次申请数量」。

    ⚠️ **本端点不写库、不生成计价申请记录** —— 只是把 Excel 翻译成界面上的一份编辑值。
       真正的计价申请仍由用户核对金额后点「提交」（``POST /{cid}/pricing-applies``）产生。
       故权限用 ``supply:read``（与「下载导入模板」同档）：它能改的只是**本端会话内的
       一张表单**，落库仍需 ``supply:write``。合同的可见性校验照常由 ``make_contract_dep`` 兜底。

    模板来源：``GET /export/supply-contracts/{cid}/pricing-template``（首推），或用户
    自己在 ``/export/supply-contracts/{cid}`` 的导出结果末列补一列「本次申请数量」
    —— 解析按**表头名**定位列，两种来源都认。
    """
    contract = await db.get(models.SupplyContract, cid)
    if not contract:
        raise HTTPException(status_code=404, detail="供货合同不存在")
    content = await read_import_excel(file_obj)  # P1-5：扩展名白名单 + 大小 413 + ZIP 魔数
    items = (await db.execute(
        select(models.SupplyItem).where(
            models.SupplyItem.contract_id == cid,
            models.SupplyItem.deleted_at.is_(None),  # 0097：计价导入校验/展示只看在用明细
        )
    )).scalars().all()
    mats = {m.id: m for m in (await db.execute(select(models.Material))).scalars().all()}
    return await run_in_threadpool(build_pricing_import_result, content, items, mats)


@router.get("/{cid}/pricing-applies", response_model=List[schemas.PricingApplyRead],
            dependencies=[Depends(make_contract_dep("supply:read"))])
async def list_pricing_applies(cid: int,
                               response: Response,
                               limit: int = Query(200, ge=1, le=500, description="每页条数（S9：默认 200，最大 500，合同级明细放宽上限）"),
                               offset: int = Query(0, ge=0, description="偏移量"),
                               db: AsyncSession = Depends(get_db)):
    """S9 分页：默认 200 条/页，X-Total-Count 回传该合同全量数。
    已收款聚合对本页 id 集合**一次 GROUP BY** 完成（审计 P2-#9：原为页内逐行 SUM，页内 N+1）。"""
    applies = await paginate(
        db,
        select(models.PricingApply).where(models.PricingApply.contract_id == cid)
        .order_by(models.PricingApply.id.desc()),
        response=response, limit=limit, offset=offset,
    )

    # 获取合同对应的客户名称
    contract_res = await db.execute(
        select(models.SupplyContract.customer_id)
        .where(models.SupplyContract.id == cid)
    )
    contract = contract_res.fetchone()
    if not contract:
        raise HTTPException(status_code=404, detail="供货合同不存在")
    
    # 获取客户名称
    customer_res = await db.execute(
        select(models.Customer.name)
        .where(models.Customer.id == contract.customer_id)
    )
    customer_name = customer_res.scalar_one_or_none()
    
    # 计算每个计价申请的已收款金额和待收款金额。
    # 审计 P2-#9：原实现是「页内逐行 SUM」—— 每页最多 200 次数据库往返（N+1），与本接口
    # docstring 声明的「切片后不再逐行查询」不符。改为对本页 id 集合做**一次** GROUP BY 聚合，
    # 再在 Python 侧映射；无收款记录的申请不在结果集中，用 .get() 兜 0。
    recv_map: dict = {}
    ded_map: dict = {}  # 本笔抵扣额（R-0203）：净额待收款要用，稍后也传给 fill 复用
    if applies:
        rows = (await db.execute(
            select(
                models.SupplyCollection.pricing_apply_id,
                func.sum(models.SupplyCollection.amount),
            )
            .where(models.SupplyCollection.pricing_apply_id.in_([a.id for a in applies]),
                   models.SupplyCollection.voided_at.is_(None))  # B4-01：作废收款不计入
            .group_by(models.SupplyCollection.pricing_apply_id)
        )).all()
        recv_map = {pid: total for pid, total in rows}
        ded_map = {
            pid: float(total or 0)
            for pid, total in (await db.execute(
                select(
                    models.SupplyPricingDeduction.pricing_apply_id,
                    func.coalesce(func.sum(models.SupplyPricingDeduction.amount), 0),
                )
                .where(models.SupplyPricingDeduction.pricing_apply_id.in_([a.id for a in applies]))
                .group_by(models.SupplyPricingDeduction.pricing_apply_id)
            )).all()
        }
    for apply in applies:
        received_amount = recv_map.get(apply.id) or 0.0

        # 待收款金额（R-0203 净额口径）= 本笔请款额 − 已收款金额；
        # 普通申请本笔请款额 = 含税 − 本笔抵扣（「申请 10 万、抵扣 2 万 ⇒ 实际请款 8 万」），
        # 无项目请款自身不被核销（被核销的是普通侧的请款额）⇒ 仍按全额。
        # ⚠️ amount_with_tax / received_amount 都是 Decimal（NUMERIC）：必须都转 float 再相减，
        # 否则 float(Decimal) - Decimal 抛 TypeError → 列表接口 500（任何「有收款记录」的合同必触发）。
        amount_with_tax = apply.amount_with_tax or 0.0
        deducted = 0.0 if apply.is_lump_sum else ded_map.get(apply.id, 0.0)
        pending_amount = float(amount_with_tax) - deducted - float(received_amount)

        # 设置到返回对象中（统一为 float，避免 ORM 对象上挂 Decimal 经 model_validate 后类型漂移）
        apply.received_amount = float(received_amount)
        apply.pending_amount = pending_amount
        apply.customer_name = customer_name
    
    reads = [schemas.PricingApplyRead.model_validate(r) for r in applies]
    await fill_creator(db, reads)  # 回填提交人（created_by → username），供前端展示
    await fill_pricing_deductions(db, reads, cid, by_apply=ded_map)  # 回填抵扣字段（R-0203），含合同级待抵扣余额
    return reads
