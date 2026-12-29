"""采购 · 付款与计价（R-0336 4B：从 purchase.py 按域拆出）。"""
"""采购合同管理：合同/明细 CRUD、下单、到货跟踪、支付管理、数量调整、计价管理。"""
from decimal import Decimal

# R-0320：Decimal 与 float 直接比较会让 mypy 推断退化，也违反金额精度纪律（§⑱）
_EPS = Decimal("1e-9")
from typing import List
from fastapi import APIRouter, Depends, HTTPException, File, UploadFile, Response, Query
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import delete, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import get_db
from .. import models, schemas, money
from ..doc_void import mark_voided, revert_accum, revert_amount_shares
from ..contract_acl import make_contract_dep
from ..helpers import fill_creator, paginate, read_import_excel
from ..money import r2, r4
from ..rounding import _exact_total, display_line_amount, apportion_with_cap
from ..number_checks import purchase_pricing_guard, purchase_payment_guard, _r, lock_contract_money
from ..numbering_alloc import allocate_no, release_no  # 编号分配/回收（S15 下沉；release_no 见 R-0229）
from .supply import build_pricing_import_result, _is_dedup_violation
# ⚠️ 刻意**不再**引入 _cate_key / _sync_import_categories：采购已取消四级分类，
#    导入去重口径收紧为「仅 material_id」，也不再同步分类主数据。
#    这两个函数在 supply.py 中原样保留，供货侧照常使用。


from .purchase import _applied_pending_purchase, fill_purchase_pricing_deductions

router = APIRouter(prefix="/purchase-contracts", tags=["采购合同管理"])


@router.post("/{cid}/payments", response_model=schemas.PurchasePaymentRead, summary="供应商付款")
async def create_payment(
    cid: int,
    payload: schemas.PurchasePaymentCreate,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(make_contract_dep("purchase:write")),
):
    contract = await db.get(models.PurchaseContract, cid)
    if not contract:
        raise HTTPException(status_code=404, detail="采购合同不存在")
    # 🔴 2026-10-28 审计 B6：合同级资金互斥（见 number_checks.lock_contract_money）。
    #    付款是「对 purchase_payments 求 SUM → 与合同总额比 → INSERT」的典型幻影读形态。
    await lock_contract_money(db, "purchase", cid)
    # 对应请款（计价申请）必选且必须属于本合同
    pa = await db.get(models.PurchasePricingApply, payload.pricing_apply_id)
    if not pa or pa.contract_id != cid:
        raise HTTPException(status_code=400, detail="所选对应请款不存在或不属于该合同")
    if pa.voided_at is not None:  # B4-05：作废是终态，不得再挂付款
        raise HTTPException(status_code=400, detail="所选对应请款已作废，不可付款")
    # 无具体项目请款（整笔请款）不支持指定归属明细：付款在全合同范围内按各设备金额占比分摊。
    if pa.is_lump_sum and payload.purchase_item_id is not None:
        raise HTTPException(status_code=400, detail="无具体项目请款不支持指定归属明细，请保持「不指定」")
    # 行锁：锁住本合同全部采购明细，使同一合同的并发付款串行化（与 supply_collection_guard 同款）。
    # 付款累计额是 SUM(PurchasePayment.amount) 派生、无原子累加列；不加锁时两个并发付款会读到同一份
    # paid，双双通过 purchase_payment_guard，最终累计付款超过合同含税总额。
    await db.execute(
        select(models.PurchaseItem).where(models.PurchaseItem.contract_id == cid).with_for_update()
    )
    # 待付款金额 = 本笔请款额 − 该期数已付款合计；已全额付款则不允许再付。
    # ⚠️ 放在行锁之后：create_payment 串行于 purchase_items 行锁，此处读到的已付款合计与提交是
    #    原子的，避免并发付款各自读到旧 pending 双双通过（与合同级守卫同理）。
    # R-0203 净额口径：普通申请本笔请款额 = 含税 − 本笔抵扣（「申请 10 万、抵扣 2 万 ⇒
    # 实际请款 8 万」⇒ 待付款上限同步降为净额，与 list_purchase_pricing_applies 的
    # pending_amount、前端 paymentCap 同源同式）；无项目请款自身不被核销 ⇒ 按全额。
    paid = await db.scalar(
        select(func.sum(models.PurchasePayment.amount))
        .where(models.PurchasePayment.pricing_apply_id == pa.id,
               models.PurchasePayment.voided_at.is_(None))  # B4-01：作废付款不计入已付
    ) or 0.0
    deducted = 0.0 if pa.is_lump_sum else float(await db.scalar(
        select(func.coalesce(func.sum(models.PurchasePricingDeduction.amount), 0))
        .where(models.PurchasePricingDeduction.pricing_apply_id == pa.id)
    ) or 0)
    pending = float(pa.amount_with_tax or 0) - deducted - float(paid)
    if pending <= 1e-9:
        raise HTTPException(status_code=400, detail="所选对应请款已全额付款（待付款金额为0），不可再付款")
    # 单次付款金额不得超过该期数待付款金额，否则该期数会被超额付款、待付款金额变负。
    if float(payload.amount) > pending + 1e-9:
        raise HTTPException(
            status_code=400,
            detail=f"本次付款金额（{r2(payload.amount)}）超过该期数待付款金额（{r2(pending)}），不可付款",
        )
    # 单号：后端自动分配（allocate_no 锁内取最小未用号，PY 前缀；模板由设置页配置）
    payment_no = await allocate_no(db, "PY", contract_no=contract.contract_no)
    # 数字逻辑关系检查：累计付款不得超过合同含税总额；若指定归属明细，该明细已付款也不得超过其含税总价。
    # 无具体项目请款强制全合同分摊（target=None），不按单明细校验超额。
    guard_item_id = None if pa.is_lump_sum else payload.purchase_item_id
    await purchase_payment_guard(db, cid, payload.amount, guard_item_id)
    payment = models.PurchasePayment(
        contract_id=cid,
        created_by=current_user.id,
        purchase_item_id=payload.purchase_item_id,
        pricing_apply_id=payload.pricing_apply_id,
        payment_no=payment_no,
        amount=payload.amount,
        pay_date=payload.pay_date,
        payee=payload.payee,
        method=payload.method,
        remark=payload.remark,
    )
    db.add(payment)
    await db.flush()
    # 将付款金额计入采购明细（指定明细 or 按比例分摊）
    # ⚠️ 0097：软删行不参与分摊候选与占比（与展示口径一致）。
    items = (
        await db.execute(select(models.PurchaseItem).where(
            models.PurchaseItem.contract_id == cid,
            models.PurchaseItem.deleted_at.is_(None),
        ))
    ).scalars().all()
    if payload.purchase_item_id:
        target = next((i for i in items if i.id == payload.purchase_item_id), None)
        if not target:
            raise HTTPException(status_code=400, detail="付款归属明细不属于该合同")
        await db.execute(
            text("UPDATE purchase_items SET paid_amount = round(CAST(paid_amount + :a AS NUMERIC), 2) WHERE id = :iid"),
            {"a": payload.amount, "iid": target.id},
        )
        # 分摊明细落库（2026-10-18）：指定归属 = 全额进一行，weight 无比例含义置 NULL
        db.add(models.PurchasePaymentShare(
            payment_id=payment.id, purchase_item_id=target.id,
            share_amount=payload.amount, weight=None,
        ))
    else:
        if pa.is_lump_sum:
            # 无具体项目请款：在全合同范围内按各设备「含税行金额(line_amount)」占比分摊。
            # 需求 4：同物资编码但分类不同的设备视为不同设备——每个 PurchaseItem 是独立行、
            # 各自 line_amount，按 item 级权重天然满足，绝不会按 material 合并。
            target_items = [pi for pi in items if float(getattr(pi, "line_amount", 0) or 0) > 0]
            if not target_items:
                raise HTTPException(
                    status_code=400,
                    detail="该合同下没有可分摊的采购明细（各设备含税金额均为0），无法按设备占比分摊",
                )
            weight_map = {pi.id: float(pi.line_amount or 0) for pi in target_items}
        else:
            # 普通计价申请：按所选请款期数对应设备的「本期请款金额」占比分摊——
            # 权重来自本期计价申请明细快照 PurchasePricingApply.items[].amount，仅对属于本合同的
            # 那些设备（item_id）回写 paid_amount，而非全合同所有设备。
            pa_items = pa.items or []
            weight_map: dict = {}  # type: ignore[no-redef]  # if/else 两分支各定义一次
            for it in pa_items:
                if not isinstance(it, dict):
                    continue
                iid = it.get("item_id")
                amt = float(it.get("amount") or 0)
                if iid is None or amt <= 0:
                    continue
                weight_map[iid] = weight_map.get(iid, 0.0) + float(amt)
            # 仅对「属于本合同」且「出现在本期请款明细」的设备回写
            target_items = [pi for pi in items if pi.id in weight_map]
            if not target_items:
                # 本期请款明细里的 item_id 已全部失效（明细被删 / 库重建 reseed 导致快照指向不到行），
                # 无法按设备占比分摊；诚实报错，避免静默落到全合同或单设备。
                raise HTTPException(
                    status_code=400,
                    detail="所选对应请款的明细项已失效（可能采购明细已被删除或数据库已重建），"
                           "无法按设备占比分摊；请指定归属明细，或重新提交计价申请",
                )
        # 按比例分摊（审计 P2：最大余数法 + 逐轮封顶，整数分分配）
        # ⚠️ 不能用「前 N-1 行各自 HALF_UP 量化、末行 = 总额 − 前 N-1 行」：
        # 当大量小权重明细各自进位时，前 N-1 行之和会超过总额，末行变负 →
        # paid_amount 负值（数据损坏），并可能误导逐明细守卫。
        # 每台设备 cap = 未付额（含税总价 − 已付，负数按 0 兜底）：已付满设备自动剔除；
        # 比例算出的份额超 cap 时截断、差额再分配，保证 Σ == 本次付款且每台 ≤ 未付额。
        # weights/caps hoist 成变量：分摊明细落库要复用 weights 作权重快照（R-0202）。
        weights = [Decimal(str(weight_map[pi.id])) for pi in target_items]
        caps = [Decimal(str(max(display_line_amount(pi) - _r(pi.paid_amount), 0.0))) for pi in target_items]
        shares = apportion_with_cap(
            amount=Decimal(str(payload.amount)),
            weights=weights,
            caps=caps,
        )
        for pi, share, w in zip(target_items, shares, weights):
            await db.execute(
                text("UPDATE purchase_items SET paid_amount = round(CAST(paid_amount + :s AS NUMERIC), 2) WHERE id = :iid"),
                {"s": share, "iid": pi.id},
            )
            # 分摊明细落库（2026-10-18）：连 0 份额行一起写——被封顶/本轮分到 0 的
            # 设备如实可见（份额算完即弃是当初的设计缺口，见 R-0202）
            db.add(models.PurchasePaymentShare(
                payment_id=payment.id, purchase_item_id=pi.id,
                share_amount=share, weight=w,
            ))
    try:
        await db.commit()
    except IntegrityError as exc:
        await db.rollback()
        orig = getattr(exc, "orig", None)
        sqlstate = getattr(orig, "sqlstate", None) or getattr(orig, "pgcode", None)
        if sqlstate == "23505":
            raise HTTPException(status_code=400, detail="付款单号冲突，请重试")
        raise HTTPException(status_code=400, detail="数据不满足数据库约束，写入被拒绝，请检查填写内容后重试")
    await db.refresh(payment)
    ret = schemas.PurchasePaymentRead.model_validate(payment)
    await fill_creator(db, [ret])  # 回填操作账号（username），供前端展示
    await fill_payment_shares(db, [ret])  # 回充分摊明细（含设备名），供前端「分摊」弹窗
    return ret


@router.post("/{cid}/pricing-applies/{paid}/void", response_model=schemas.PurchasePricingApplyRead,
             summary="作废采购计价申请（按 items 逐行回退 priced_qty）")
async def void_purchase_pricing_apply(
    cid: int,
    paid: int,
    payload: schemas.VoidRequest,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(make_contract_dep("purchase:write")),
):
    """**作废**一张采购计价申请（R-0239）。与 `void_pricing_apply` 左右对称。

    回退按 `items` 逐行扣 `purchase_items.priced_qty`；整笔请款无 items ⇒ 无需回退。
    无单号列 ⇒ 不走 `void_no`。守卫：未作废的付款单引用 ⇒ 拒绝。
    """
    contract = await db.get(models.PurchaseContract, cid)
    if not contract:
        raise HTTPException(status_code=404, detail="采购合同不存在")
    p = await db.scalar(
        select(models.PurchasePricingApply).where(
            models.PurchasePricingApply.id == paid,
            models.PurchasePricingApply.contract_id == cid,
        ).with_for_update()
    )
    if not p:
        raise HTTPException(status_code=404, detail="记录不存在")
    if p.voided_at is not None:  # 幂等：不再回退
        return schemas.PurchasePricingApplyRead.model_validate(p)

    pay = await db.scalar(
        select(func.count(models.PurchasePayment.id)).where(
            models.PurchasePayment.pricing_apply_id == paid,
            models.PurchasePayment.voided_at.is_(None),
        )
    )
    if pay:
        raise HTTPException(
            status_code=400,
            detail="该计价申请仍有未作废的付款单引用，请先作废对应付款",
        )
    # B4-03：作废整笔请款前，须先作废抵扣它的普通申请（否则抵扣池与已抵扣额失衡）
    if p.is_lump_sum:
        used = await db.scalar(
            select(func.count(models.PurchasePricingDeduction.id))
            .select_from(models.PurchasePricingDeduction)
            .join(models.PurchasePricingApply,
                  models.PurchasePricingApply.id == models.PurchasePricingDeduction.pricing_apply_id)
            .where(models.PurchasePricingDeduction.lump_pricing_apply_id == paid,
                   models.PurchasePricingApply.voided_at.is_(None))
        )
        if used:
            raise HTTPException(
                status_code=400,
                detail="该无项目请款已被其他计价申请抵扣，请先作废对应抵扣方申请",
            )
    # B4-03：作废后释放本笔作为抵扣方占用的额度
    await db.execute(
        delete(models.PurchasePricingDeduction)
        .where(models.PurchasePricingDeduction.pricing_apply_id == paid)
    )

    for it in (p.items or []):
        if not isinstance(it, dict):
            continue
        iid = it.get("item_id")
        qty = it.get("qty") or 0
        if iid and abs(float(qty)) > 1e-9:
            await revert_accum(
                db, table="purchase_items", column="priced_qty",
                item_id=int(iid), delta=float(qty), label="作废采购计价申请",
            )
    await mark_voided(db, p, None,
                      reason=payload.reason, actor_id=current_user.id)
    await db.commit()
    await db.refresh(p)
    return schemas.PurchasePricingApplyRead.model_validate(p)


@router.post("/{cid}/payments/{pid}/void", response_model=schemas.PurchasePaymentRead,
             summary="作废付款单（按分摊明细逐行回退 paid_amount）")
async def void_payment(
    cid: int,
    pid: int,
    payload: schemas.VoidRequest,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(make_contract_dep("purchase:write")),
):
    """**作废**一张付款单（R-0239）。与 `void_collection` 左右对称。

    回退必须**逐行按份额扣**（`purchase_payment_shares`），不能整笔减到一条明细上 ——
    单行余额是 `purchase_payment_guard` 的上限判据，总额对得上不代表单行对。

    ⚠️ 历史单（R-0234 实证的那类：`purchase_items#5/#6` 有值而 shares 零行）：
    `shares` 为空但单据带归属明细 ⇒ 退回归属明细整笔；两者都没有 ⇒ **拒绝作废**。
    """
    contract = await db.get(models.PurchaseContract, cid)
    if not contract:
        raise HTTPException(status_code=404, detail="采购合同不存在")
    p = await db.scalar(
        select(models.PurchasePayment).where(
            models.PurchasePayment.id == pid, models.PurchasePayment.contract_id == cid
        ).with_for_update()
    )
    if not p:
        raise HTTPException(status_code=404, detail="记录不存在")
    if p.voided_at is not None:  # 幂等：不再回退
        ret = schemas.PurchasePaymentRead.model_validate(p)
        await fill_payment_shares(db, [ret])
        return ret

    pm = await db.scalar(
        select(func.count(models.PaymentMatch.id)).where(models.PaymentMatch.payment_id == pid)
    )
    if pm:
        raise HTTPException(
            status_code=400,
            detail="该付款单已被资金流向匹配引用，请先在匹配页移除相关匹配后再作废",
        )

    shares = (
        await db.execute(
            select(models.PurchasePaymentShare).where(
                models.PurchasePaymentShare.payment_id == pid
            )
        )
    ).scalars().all()
    # 回退对象**只认分摊明细**（create_payment 的两个分支都会写 PurchasePaymentShare）
    # ⇒ 没有份额行 = 数据异常。⚠️ 2026-11-09 删除「无份额时退回归属明细」的兼容分支
    # （那服务的是 2026-10-18 分摊表落库前的付款单，本项目无此类存量）。
    if not shares:
        raise HTTPException(
            status_code=400,
            detail="该付款单没有分摊明细，无法确定回退对象；请先核对数据后再作废",
        )
    rows = [(s.purchase_item_id, s.share_amount) for s in shares]

    await revert_amount_shares(
        db, rows, table="purchase_items", column="paid_amount", label="作废付款",
    )
    await mark_voided(db, p, p.payment_no,
                      reason=payload.reason, actor_id=current_user.id)
    await db.commit()
    await db.refresh(p)
    ret = schemas.PurchasePaymentRead.model_validate(p)
    await fill_payment_shares(db, [ret])
    return ret


@router.get("/{cid}/payments", response_model=List[schemas.PurchasePaymentRead],
            dependencies=[Depends(make_contract_dep("purchase:read"))])
async def list_payments(cid: int,
                        response: Response,
                        limit: int = Query(200, ge=1, le=500, description="每页条数（S9：默认 200，最大 500，合同级明细放宽上限）"),
                        offset: int = Query(0, ge=0, description="偏移量"),
                        db: AsyncSession = Depends(get_db)):
    """S9 分页：默认 200 条/页，X-Total-Count 回传该合同全量数。"""
    rows = await paginate(
        db,
        select(models.PurchasePayment).where(models.PurchasePayment.contract_id == cid)
        .order_by(models.PurchasePayment.id.desc()),
        response=response, limit=limit, offset=offset,
    )
    out = [schemas.PurchasePaymentRead.model_validate(p) for p in rows]
    await fill_creator(db, out)  # 批量回填操作账号（username）
    await fill_payment_shares(db, out)  # 回充分摊明细（含设备名），供前端「分摊」弹窗
    return out


async def fill_payment_shares(db, reads) -> None:
    """批量回填付款的分摊明细（``fill_collection_shares`` 的采购侧对称实现）。"""
    if not reads:
        return
    rows = (
        await db.execute(
            select(models.PurchasePaymentShare)
            .where(models.PurchasePaymentShare.payment_id.in_([r.id for r in reads]))
            .order_by(models.PurchasePaymentShare.id)
        )
    ).scalars().all()
    by_rec: dict = {}
    if rows:
        names = {
            i: (n, s)
            for i, n, s in (
                await db.execute(
                    select(models.PurchaseItem.id, models.PurchaseItem.name, models.PurchaseItem.spec)
                    .where(models.PurchaseItem.id.in_({r.purchase_item_id for r in rows}))
                )
            ).all()
        }
        for r in rows:
            n, s = names.get(r.purchase_item_id, (None, None))
            # 2026-12-28（走查 L-09）：与收款侧同口径 —— 构造 Read 实例而非 dict。
            by_rec.setdefault(r.payment_id, []).append(
                schemas.PurchasePaymentShareRead(
                    purchase_item_id=r.purchase_item_id,
                    item_name=n,
                    item_spec=s,
                    weight=float(r.weight) if r.weight is not None else None,
                    share_amount=float(r.share_amount),
                )
            )
    for r in reads:
        r.shares = by_rec.get(r.id, [])


# ------------------------- 明细数量调整（带审计日志） -------------------------
@router.post("/{cid}/pricing-applies", response_model=schemas.PurchasePricingApplyRead, summary="提交计价申请")
async def create_purchase_pricing_apply(
    cid: int,
    payload: schemas.PurchasePricingApplyCreate,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(make_contract_dep("purchase:write")),
):
    contract = await db.get(models.PurchaseContract, cid)
    if not contract:
        raise HTTPException(status_code=404, detail="采购合同不存在")
    # B4-12：合同级资金互斥（与供货侧 create_pricing_apply 对齐）——必须在任何校验读取之前
    await lock_contract_money(db, "purchase", cid)
    # 期数唯一性（与供货侧对称）：同一合同下不允许重复提交相同计价期数。
    if await db.scalar(
        select(models.PurchasePricingApply.id).where(
            models.PurchasePricingApply.contract_id == cid,
            models.PurchasePricingApply.period == payload.period,
        )
    ):
        raise HTTPException(status_code=400, detail=f"计价期数「{payload.period}」已存在，不能重复提交")
    # ⚠️ 行锁（SELECT ... FOR UPDATE）：与供货侧 create_pricing_apply 同口径——
    #    按 purchase_items.priced_qty 累计列做「读余量 → 校验 → UPDATE 累加」，
    #    不加锁时并发计价申请双双通过 purchase_pricing_guard，priced_qty 可超计划量。
    items = (await db.execute(
        select(models.PurchaseItem).where(
            models.PurchaseItem.contract_id == cid,
            # 0097：软删行不进计价 item_map（不可给已删明细计价）；锁面同步缩小。
            models.PurchaseItem.deleted_at.is_(None),
        ).with_for_update()
    )).scalars().all()
    item_map = {it.id: it for it in items}
    # 已请款合计（净额口径，R-0203）：Σ普通(含税−本笔抵扣) + Σ无项目全额。
    # 用于「未请款金额」校验——无具体项目请款不得超过该余额；普通申请的
    # 「含税−抵扣」净额同样不得超过该余额（防合同总额被两条流合谋请超）。
    # 合同含税总额口径与采购侧付款 guard 一致（round(Σ精确,2)，HALF_UP）。
    applied, pending_deduct = await _applied_pending_purchase(db, cid)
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
        #    同时规避 float 除法精度丢失；落库前 r2 归一为 float。
        amt_tax = Decimal(str(payload.amount_with_tax))
        rate = Decimal(str(contract.tax_rate or 0))
        amt_no_tax = (amt_tax / (1 + rate)) if rate > 0 else amt_tax
        rec = models.PurchasePricingApply(
            contract_id=cid, period=payload.period, apply_date=payload.apply_date,
            count=0, amount_no_tax=r2(amt_no_tax), amount_with_tax=r2(amt_tax),
            items=[], is_lump_sum=True, created_by=current_user.id,
        )
        db.add(rec)
        # 🔴 审计 P5 A-2（2026-10-03）：与供货侧同款 —— 上面的期数判重是**先查后插**
        #   ⇒ 并发可插重复期数；迁移 0071 加了 `uq_purchase_pricing_applies_period`
        #   （⚠️ 采购侧计价申请是**独立的一张表**，约束名与供货侧不同）兜底。
        #   撞约束时翻成 **409**（可重试），并按约束名甄别（别把别的约束误报成「期数重复」）。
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
        ret = schemas.PurchasePricingApplyRead.model_validate(rec)
        ret.deducted_amount = 0.0
        ret.lump_deducted_amount = 0.0
        ret.pending_deduct_amount = r2((await _applied_pending_purchase(db, cid))[1])
        return ret

    # 普通计价申请：数字逻辑关系检查：计价数量累计不得超过各明细未计价数量
    await purchase_pricing_guard(db, cid, payload.rows)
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
        await db.execute(
            text("UPDATE purchase_items SET priced_qty = round(CAST(coalesce(priced_qty,0) + :q AS NUMERIC), 4) WHERE id = :iid"),
            {"q": qty, "iid": it.id},
        )
    if count == 0:
        raise HTTPException(status_code=400, detail="没有可申请的明细（本次申请数量均为0）")
    # ---- 抵扣无项目请款（R-0203）：两条校验 + FIFO 分配（与供货侧 create_pricing_apply 对称） ----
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
    rec = models.PurchasePricingApply(
        contract_id=cid, period=payload.period, apply_date=payload.apply_date,
        count=count, amount_no_tax=r2(sum_no_tax), amount_with_tax=r2(sum_with_tax),
        items=detail, is_lump_sum=False, created_by=current_user.id,
    )
    db.add(rec)
    await db.flush()  # 拿 rec.id 供抵扣行外键（R-0203）
    if d > Decimal("0.001"):
        # FIFO：按无项目请款 id 升序消化本次抵扣额（可跨多笔，Σ == d 由校验①保证可分完）
        # B4-03：选池排除作废整笔请款；已占用额只统计「抵扣方未作废」的抵扣行
        lumps = (await db.execute(
            select(models.PurchasePricingApply)
            .where(models.PurchasePricingApply.contract_id == cid,
                   models.PurchasePricingApply.is_lump_sum.is_(True),
                   models.PurchasePricingApply.voided_at.is_(None))
            .order_by(models.PurchasePricingApply.id)
        )).scalars().all()
        taken: dict = {}
        if lumps:
            taken = {
                r[0]: float(r[1])
                for r in (await db.execute(
                    select(
                        models.PurchasePricingDeduction.lump_pricing_apply_id,
                        func.coalesce(func.sum(models.PurchasePricingDeduction.amount), 0),
                    )
                    .join(models.PurchasePricingApply,
                          models.PurchasePricingApply.id == models.PurchasePricingDeduction.pricing_apply_id)
                    .where(models.PurchasePricingDeduction.lump_pricing_apply_id.in_([lump.id for lump in lumps]),
                           models.PurchasePricingApply.voided_at.is_(None))
                    .group_by(models.PurchasePricingDeduction.lump_pricing_apply_id)
                )).all()
            }
        remaining = d
        for lump in lumps:
            if remaining <= Decimal("0.001"):
                break
            avail = Decimal(str(lump.amount_with_tax)) - Decimal(str(taken.get(lump.id, 0.0)))
            take = min(remaining, avail)
            if take > Decimal("0.001"):
                db.add(models.PurchasePricingDeduction(
                    pricing_apply_id=rec.id, lump_pricing_apply_id=lump.id, amount=r2(float(take)),
                ))
                remaining -= take
        if remaining > Decimal("0.001"):
            # 理论不可达（①已卡 d ≤ Σavail）；防御性失败 ⇒ 整体回滚，不写半截账
            raise HTTPException(status_code=500, detail="抵扣分配未完成（数据不一致），已回滚")
    # 🔴 审计 P5 A-2：与上面 lump_sum 分支同款兜底（非 lump_sum 分支同样会撞期数唯一约束）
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
    ret = schemas.PurchasePricingApplyRead.model_validate(rec)
    ret.deducted_amount = r2(float(d))
    ret.lump_deducted_amount = 0.0
    ret.pending_deduct_amount = r2((await _applied_pending_purchase(db, cid))[1])
    return ret


@router.post("/{cid}/pricing-applies/import-excel",
             response_model=schemas.PricingApplyImportResult,
             dependencies=[Depends(make_contract_dep("purchase:read"))],
             summary="解析计价申请 Excel（回填界面，不落库）")
async def parse_purchase_pricing_apply_excel(
    cid: int,
    file_obj: UploadFile = File(..., alias="file"),
    db: AsyncSession = Depends(get_db),
):
    """解析「计价申请」导入 Excel，返回可回填到页面输入框的「本次申请数量」。

    ⚠️ **不写库、不生成计价申请记录** —— 与供货侧同款（权限用 ``purchase:read``，
       真正落库仍需 ``purchase:write`` 走 ``POST /{cid}/pricing-applies``）。
       逐行匹配与数值校验逻辑**完全共用** ``supply.build_pricing_import_result``，
       两侧不存第二份实现。

    模板来源：``GET /export/purchase-contracts/{cid}/pricing-template``。
    """
    contract = await db.get(models.PurchaseContract, cid)
    if not contract:
        raise HTTPException(status_code=404, detail="采购合同不存在")
    content = await read_import_excel(file_obj)  # P1-5：扩展名白名单 + 大小 413 + ZIP 魔数
    items = (await db.execute(
        select(models.PurchaseItem).where(
            models.PurchaseItem.contract_id == cid,
            models.PurchaseItem.deleted_at.is_(None),  # 0097：计价导入校验/展示只看在用明细
        )
    )).scalars().all()
    mats = {m.id: m for m in (await db.execute(select(models.Material))).scalars().all()}
    return await run_in_threadpool(build_pricing_import_result, content, items, mats)


@router.get("/{cid}/pricing-applies", response_model=List[schemas.PurchasePricingApplyRead],
            dependencies=[Depends(make_contract_dep("purchase:read"))])
async def list_purchase_pricing_applies(cid: int,
                                        response: Response,
                                        limit: int = Query(200, ge=1, le=500, description="每页条数（S9：默认 200，最大 500，合同级明细放宽上限）"),
                                        offset: int = Query(0, ge=0, description="偏移量"),
                                        db: AsyncSession = Depends(get_db)):
    """S9 分页：默认 200 条/页，X-Total-Count 回传该合同全量数；切片在逐行已付款查询前完成（避免页外 N+1）。"""
    applies = await paginate(
        db,
        select(models.PurchasePricingApply).where(models.PurchasePricingApply.contract_id == cid)
        .order_by(models.PurchasePricingApply.id.desc()),
        response=response, limit=limit, offset=offset,
    )
    # 计算每个计价申请的已付款金额和待付款金额（与供货侧 list_pricing_applies 对称）。
    # 审计 P2-#9：原实现逐行 SUM → 页内 N+1，与 docstring 声明不符；改为本页 id 集合一次
    # GROUP BY 聚合后在 Python 侧映射（无付款记录的申请不在结果集，用 .get() 兜 0）。
    paid_map: dict = {}
    ded_map: dict = {}  # 本笔抵扣额（R-0203）：净额待付款要用，稍后也传给 fill 复用
    if applies:
        rows = (await db.execute(
            select(
                models.PurchasePayment.pricing_apply_id,
                func.sum(models.PurchasePayment.amount),
            )
            .where(models.PurchasePayment.pricing_apply_id.in_([a.id for a in applies]),
                   models.PurchasePayment.voided_at.is_(None))  # B4-01：作废付款不计入
            .group_by(models.PurchasePayment.pricing_apply_id)
        )).all()
        paid_map = {pid: total for pid, total in rows}
        ded_map = {
            pid: float(total or 0)
            for pid, total in (await db.execute(
                select(
                    models.PurchasePricingDeduction.pricing_apply_id,
                    func.coalesce(func.sum(models.PurchasePricingDeduction.amount), 0),
                )
                .where(models.PurchasePricingDeduction.pricing_apply_id.in_([a.id for a in applies]))
                .group_by(models.PurchasePricingDeduction.pricing_apply_id)
            )).all()
        }
    for apply in applies:
        paid_amount = paid_map.get(apply.id) or 0.0
        # ⚠️ amount_with_tax / paid_amount 都是 Decimal（NUMERIC）：必须都转 float 再相减，
        #    否则 float(Decimal) - Decimal 抛 TypeError → 列表接口 500。
        amount_with_tax = apply.amount_with_tax or 0.0
        # 待付款金额（R-0203 净额口径）= 本笔请款额 − 已付款金额；普通申请本笔请款额
        # = 含税 − 本笔抵扣，无项目请款自身不被核销 ⇒ 仍按全额（与供货侧同口径）。
        deducted = 0.0 if apply.is_lump_sum else ded_map.get(apply.id, 0.0)
        pending_amount = float(amount_with_tax) - deducted - float(paid_amount)
        apply.received_amount = float(paid_amount)
        apply.pending_amount = pending_amount
    reads = [schemas.PurchasePricingApplyRead.model_validate(r) for r in applies]
    await fill_creator(db, reads)  # 回填提交人（created_by → username），供前端展示
    await fill_purchase_pricing_deductions(db, reads, cid, by_apply=ded_map)  # 回填抵扣字段（R-0203），含合同级待抵扣余额
    return reads


# ------------------------- 明细 Excel 导入（按名称+型号规格自动匹配物资库） -------------------------
