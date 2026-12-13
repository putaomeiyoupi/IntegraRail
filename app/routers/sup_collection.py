"""供货 · 收款（甲方回款 / 收款冲销）与计价共用取数 helper。

R-0341（2026-12-07）：本文件原有 851 行 / 7 个端点，按域拆为两个模块，本文件保留
收款域（新建 / 冲销 / 列表）与计价侧也需要的共享 helper（`_applied_pending_supply`、
`_applied_pending_supply_batch`、`fill_collection_shares`）：

- ``sup_pricing``：计价申请（提交 / 作废 / Excel 解析 / 列表）

⚠️ 聚合在 ``app/main.py``（父模块不 include 子模块，否则父子互引成环）。
"""

from datetime import datetime
from decimal import Decimal

# R-0320：Decimal 与 float 直接比较会让 mypy 推断退化，也违反金额精度纪律（§⑱）
from typing import List
from fastapi import APIRouter, Depends, HTTPException, Query, Response
from sqlalchemy import case, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import get_db
from .. import models, schemas, number_checks
from ..doc_void import mark_voided, revert_amount_shares
from ..contract_acl import make_contract_dep
from ..helpers import fill_creator, paginate
from ..money import r2
from ..rounding import display_line_amount, apportion_with_cap
from ..number_checks import supply_collection_guard, _r, lock_contract_money
from ..numbering_alloc import allocate_no, release_no  # 编号分配/回收（S15 下沉；release_no 见 R-0229）



router = APIRouter(prefix="/supply-contracts", tags=["供货合同管理"])

@router.post("/{cid}/collections", response_model=schemas.SupplyCollectionRead, summary="甲方收款（计价/回款）")
async def create_collection(
    cid: int,
    payload: schemas.SupplyCollectionCreate,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(make_contract_dep("supply:write")),
):
    contract = await db.get(models.SupplyContract, cid)
    if not contract:
        raise HTTPException(status_code=404, detail="供货合同不存在")
    # 🔴 2026-10-28 审计 B6：合同级资金互斥（见 number_checks.lock_contract_money）。
    #    收款是「对 supply_collections 求 SUM → 与合同总额比 → INSERT」的典型幻影读形态。
    await lock_contract_money(db, "supply", cid)
    # 对应请款（计价申请）必选且必须属于本合同
    pa = await db.get(models.PricingApply, payload.pricing_apply_id)
    if not pa or pa.contract_id != cid:
        raise HTTPException(status_code=400, detail="所选对应请款不存在或不属于该合同")
    # 无具体项目请款（整笔请款）不支持指定归属明细：需求 3 要求固定在「不指定」，
    # 收款在全合同范围内按各设备金额占比分摊。客户端若传了 supply_item_id 属违规。
    if pa.is_lump_sum and payload.supply_item_id is not None:
        raise HTTPException(status_code=400, detail="无具体项目请款不支持指定归属明细，请保持「不指定」")
    # 行锁：锁住本合同全部供货明细，使同一合同的并发收款串行化（与 purchase_payment_guard
    # 同款做法）。收款累计额是 SUM(SupplyCollection.amount) 派生、无原子累加列；不加锁时两个
    # 并发收款会读到同一份 collected，双双通过 supply_collection_guard，最终累计收款超过合同含税总额。
    await db.execute(
        select(models.SupplyItem).where(models.SupplyItem.contract_id == cid).with_for_update()
    )
    # 待收款金额 = 本笔请款额 − 该期数已收款合计；已全额收款则不允许再收。
    # ⚠️ 放在行锁之后：create_collection 串行于 supply_items 行锁，此处读到的已收款合计与
    # 提交是原子的，避免并发收款各自读到旧 pending 双双通过（与合同级守卫同理）。
    # R-0203 净额口径：普通申请本笔请款额 = 含税 − 本笔抵扣（「申请 10 万、抵扣 2 万 ⇒
    # 实际请款 8 万」⇒ 待收款上限同步降为净额，与 list_pricing_applies 的 pending_amount、
    # 前端 collectionCap 同源同式）；无项目请款自身不被核销 ⇒ 按全额。
    received = await db.scalar(
        select(func.sum(models.SupplyCollection.amount))
        .where(models.SupplyCollection.pricing_apply_id == pa.id)
    ) or 0.0
    deducted = 0.0 if pa.is_lump_sum else float(await db.scalar(
        select(func.coalesce(func.sum(models.SupplyPricingDeduction.amount), 0))
        .where(models.SupplyPricingDeduction.pricing_apply_id == pa.id)
    ) or 0)
    pending = float(pa.amount_with_tax or 0) - deducted - float(received)
    if pending <= 1e-9:
        raise HTTPException(status_code=400, detail="所选对应请款已全额收款（待收款金额为0），不可再收款")
    # 单次收款金额不得超过该期数待收款金额（需求：金额框 ≤ 所选期数待收款金额），
    # 否则该期数会被超额收款、待收款金额变负。⚠️ 与「已全额收款」闸门同处、且在 supply_items
    # 行锁之后：并发收款串行于此锁，后者提交后前者才读到更新后的 received，故本校验并发安全。
    if float(payload.amount) > pending + 1e-9:
        raise HTTPException(
            status_code=400,
            detail=f"本次收款金额（{r2(payload.amount)}）超过该期数待收款金额（{r2(pending)}），不可收款",
        )
    # 单号：后端自动分配（allocate_no 锁内取最小未用号，RC 前缀）；批 2 起无手填通道
    collection_no = await allocate_no(db, "RC", contract_no=contract.contract_no)
    # 单号唯一性兜底（极端并发下）
    if await db.scalar(select(models.SupplyCollection).where(models.SupplyCollection.collection_no == collection_no)):
        raise HTTPException(status_code=400, detail="收款单号已存在")
    # 数字逻辑关系检查：累计收款不得超过合同含税总额；若指定归属明细，该明细已收款也不得超过其含税总价。
    # 无具体项目请款强制全合同分摊（target=None），不按单明细校验超额。
    guard_item_id = None if pa.is_lump_sum else payload.supply_item_id
    await supply_collection_guard(db, cid, payload.amount, guard_item_id)
    data = payload.model_dump()
    data["contract_id"] = cid
    data["created_by"] = current_user.id
    data["collection_no"] = collection_no
    c = models.SupplyCollection(**data)
    db.add(c)
    await db.flush()  # 拿 c.id：分摊明细行随本事务写入，与 received_amount 回写原子（同 commit）
    # ⚠️ 行锁（L1682 的 SELECT ... FOR UPDATE）仅在事务提交时释放。若在此处先 commit，
    # 下方 received_amount 的分摊回写尚未提交，并发收款会读到旧 received_amount 双双通过
    # supply_collection_guard 导致超额收款（与采购付款对称）。故统一在「分摊回写完成后」
    # 一次性 commit（见文件末尾），保证守卫读到的是已提交的累计值。
    # 将收款金额计入供货明细（指定明细 or 按比例分摊）
    # ⚠️ 0097：软删行不参与分摊候选与占比（占比分母 = 在用明细，与展示口径一致）。
    items = (
        await db.execute(select(models.SupplyItem).where(
            models.SupplyItem.contract_id == cid,
            models.SupplyItem.deleted_at.is_(None),
        ))
    ).scalars().all()
    if payload.supply_item_id:
        target = next((i for i in items if i.id == payload.supply_item_id), None)
        if not target:
            raise HTTPException(status_code=400, detail="收款归属的供货明细不属于该合同")
        await db.execute(
            text("UPDATE supply_items SET received_amount = round(CAST(received_amount + :a AS NUMERIC), 2) WHERE id = :iid"),
            {"a": payload.amount, "iid": target.id},
        )
        # 分摊明细落库（2026-10-18）：指定归属 = 全额进一行，weight 无比例含义置 NULL
        db.add(models.SupplyCollectionShare(
            collection_id=c.id, supply_item_id=target.id,
            share_amount=payload.amount, weight=None,
        ))
    else:
        if pa.is_lump_sum:
            # 无具体项目请款：在全合同范围内按各设备「含税行金额(line_amount)」占比分摊。
            # 需求 4：同物资编码但分类不同的设备视为不同设备——每个 SupplyItem 是独立行、
            # 各自 line_amount，按 item 级权重天然满足，绝不会按 material 合并。
            target_items = [si for si in items if float(getattr(si, "line_amount", 0) or 0) > 0]
            if not target_items:
                raise HTTPException(
                    status_code=400,
                    detail="该合同下没有可分摊的供货明细（各设备含税金额均为0），无法按设备占比分摊",
                )
            weight_map = {si.id: float(si.line_amount or 0) for si in target_items}
        else:
            # 普通计价申请：按所选请款期数对应设备的「本期请款金额」占比分摊——
            # 权重来自本期计价申请明细快照 PricingApply.items[].amount，仅对属于本合同的
            # 那些设备（item_id）回写 received_amount，而非全合同所有设备。
            pa_items = pa.items or []
            weight_map: dict = {}  # type: ignore[no-redef]  # if/else 两分支各定义一次，非 bug
            for it in pa_items:
                if not isinstance(it, dict):
                    continue
                iid = it.get("item_id")
                amt = float(it.get("amount") or 0)
                if iid is None or amt <= 0:
                    continue
                weight_map[iid] = weight_map.get(iid, 0.0) + float(amt)
            # 仅对「属于本合同」且「出现在本期请款明细」的设备回写
            target_items = [si for si in items if si.id in weight_map]
            if not target_items:
                # 本期请款明细里的 item_id 已全部失效（明细被删 / 库重建 reseed 导致快照指向不到行），
                # 无法按设备占比分摊；诚实报错，避免静默落到全合同或单设备。
                raise HTTPException(
                    status_code=400,
                    detail="所选对应请款的明细项已失效（可能供货明细已被删除或数据库已重建），"
                           "无法按设备占比分摊；请指定归属明细，或重新提交计价申请",
                )
        # 按比例分摊（审计 P2：最大余数法 + 逐轮封顶，整数分分配）
        # ⚠️ 不能用「前 N-1 行各自 HALF_UP 量化、末行 = 总额 − 前 N-1 行」：
        # 当大量小权重明细各自进位时，前 N-1 行之和会超过总额，末行变负 →
        # received_amount 负值（数据损坏），并可能误导逐明细守卫。
        # 每台设备 cap = 未收额（含税总价 − 已收，负数按 0 兜底）：已满设备自动剔除；
        # 比例算出的份额超 cap 时截断、差额再分配，保证 Σ == 本次收款且每台 ≤ 未收额。
        # weights/caps hoist 成变量：分摊明细落库要复用 weights 作权重快照（R-0202）。
        weights = [Decimal(str(weight_map[si.id])) for si in target_items]
        caps = [Decimal(str(max(display_line_amount(si) - _r(si.received_amount), 0.0))) for si in target_items]
        shares = apportion_with_cap(
            amount=Decimal(str(payload.amount)),
            weights=weights,
            caps=caps,
        )
        for si, share, w in zip(target_items, shares, weights):
            await db.execute(
                text("UPDATE supply_items SET received_amount = round(CAST(received_amount + :s AS NUMERIC), 2) WHERE id = :iid"),
                {"s": share, "iid": si.id},
            )
            # 分摊明细落库（2026-10-18）：连 0 份额行一起写——被封顶/本轮分到 0 的
            # 设备如实可见（份额算完即弃是当初的设计缺口，见 R-0202）
            db.add(models.SupplyCollectionShare(
                collection_id=c.id, supply_item_id=si.id,
                share_amount=share, weight=w,
            ))
    # 收款金额计入明细后必须显式提交：get_db 退出时关闭会话会回滚未提交的改动，
    # 否则守卫读到的 received_amount 恒为旧值、可超额收款（与采购付款 create_payment 对称）。
    await db.commit()
    await db.refresh(c)
    ret = schemas.SupplyCollectionRead.model_validate(c)
    await fill_creator(db, [ret])  # 回填操作账号（username），供前端展示
    await fill_collection_shares(db, [ret])  # 回充分摊明细（含设备名），供前端「分摊」弹窗
    return ret


async def _applied_pending_supply(db: AsyncSession, cid: int) -> tuple[float, float]:
    """本合同「已请款（净额口径）+ 待抵扣」（R-0203，合同详情/提交校验/弹窗展示同一出处）。

    已请款 = Σ普通(含税 − 本笔抵扣) + Σ无项目请款(全额)
    待抵扣 = Σ无项目请款 − Σ已抵扣（max(0,·) 兜底，理论上校验保证非负）

    ⚠️ 2026-10-18 口径切换：原 applied = Σ全部 amount_with_tax（无项目与普通混算）；
       用户拍板「净额入账」后改为上式。**无抵扣记录的老合同**两式结果完全一致
       （deductions 为空 ⇒ 净额=全额），历史显示零漂移。
    """
    ded_sub = (
        select(
            models.SupplyPricingDeduction.pricing_apply_id.label("pid"),
            func.coalesce(func.sum(models.SupplyPricingDeduction.amount), 0).label("ded"),
        )
        .group_by(models.SupplyPricingDeduction.pricing_apply_id)
        .subquery()
    )
    applied = await db.scalar(
        select(
            func.coalesce(
                func.sum(
                    case(
                        (models.PricingApply.is_lump_sum.is_(True), models.PricingApply.amount_with_tax),
                        else_=models.PricingApply.amount_with_tax - func.coalesce(ded_sub.c.ded, 0),
                    )
                ),
                0,
            )
        )
        .select_from(models.PricingApply)
        .outerjoin(ded_sub, ded_sub.c.pid == models.PricingApply.id)
        .where(models.PricingApply.contract_id == cid)
    )
    lump_total = await db.scalar(
        select(func.coalesce(func.sum(models.PricingApply.amount_with_tax), 0))
        .where(models.PricingApply.contract_id == cid,
               models.PricingApply.is_lump_sum.is_(True),
               models.PricingApply.voided_at.is_(None))  # R-0239 V4：作废行不算数
    )
    deducted = await db.scalar(
        select(func.coalesce(func.sum(models.SupplyPricingDeduction.amount), 0))
        .join(models.PricingApply, models.PricingApply.id == models.SupplyPricingDeduction.pricing_apply_id)
        .where(models.PricingApply.contract_id == cid,
               models.PricingApply.voided_at.is_(None))
    )
    return float(applied or 0), max(0.0, float(lump_total or 0) - float(deducted or 0))


async def _applied_pending_supply_batch(db: AsyncSession, cids: list) -> dict:
    """``_applied_pending_supply`` 的列表批量版（审计 P2 同款：GROUP BY 各 1 条，无 N+1）。"""
    ded_sub = (
        select(
            models.SupplyPricingDeduction.pricing_apply_id.label("pid"),
            func.coalesce(func.sum(models.SupplyPricingDeduction.amount), 0).label("ded"),
        )
        .group_by(models.SupplyPricingDeduction.pricing_apply_id)
        .subquery()
    )
    applied_rows: dict[int, Decimal] = dict((await db.execute(
        select(
            models.PricingApply.contract_id,
            func.coalesce(
                func.sum(
                    case(
                        (models.PricingApply.is_lump_sum.is_(True), models.PricingApply.amount_with_tax),
                        else_=models.PricingApply.amount_with_tax - func.coalesce(ded_sub.c.ded, 0),
                    )
                ),
                0,
            ),
        )
        .select_from(models.PricingApply)
        .outerjoin(ded_sub, ded_sub.c.pid == models.PricingApply.id)
        .where(models.PricingApply.contract_id.in_(cids))
        .group_by(models.PricingApply.contract_id)
    )).all())
    lump_rows: dict[int, Decimal] = dict((await db.execute(
        select(
            models.PricingApply.contract_id,
            func.coalesce(func.sum(models.PricingApply.amount_with_tax), 0),
        )
        .where(models.PricingApply.contract_id.in_(cids), models.PricingApply.is_lump_sum.is_(True))
        .group_by(models.PricingApply.contract_id)
    )).all())
    ded_rows: dict[int, Decimal] = dict((await db.execute(
        select(
            models.PricingApply.contract_id,
            func.coalesce(func.sum(models.SupplyPricingDeduction.amount), 0),
        )
        .select_from(models.SupplyPricingDeduction)
        .join(models.PricingApply, models.PricingApply.id == models.SupplyPricingDeduction.pricing_apply_id)
        .where(models.PricingApply.contract_id.in_(cids))
        .group_by(models.PricingApply.contract_id)
    )).all())
    return {
        cid: (
            float(applied_rows.get(cid, 0) or 0),
            max(0.0, float(lump_rows.get(cid, 0) or 0) - float(ded_rows.get(cid, 0) or 0)),
        )
        for cid in cids
    }


async def fill_collection_shares(db, reads) -> None:
    """批量回填收款的分摊明细（``fill_creator`` 同款模式：一次查份额行 + 一次查设备名）。

    ``shares`` 是 schema-only 展示字段（ORM 上无同名属性），``model_validate``
    不会带出，必须显式回填。落库前的历史收款无份额行 ⇒ ``shares=[]``，
    前端据此显示「未记录分摊明细」，**不反推**（权重/cap 都是历史值）。

    Args:
        db: 异步会话。
        reads: 已 ``model_validate`` 的 Read schema 列表（可为空）。
    """
    if not reads:
        return
    rows = (
        await db.execute(
            select(models.SupplyCollectionShare)
            .where(models.SupplyCollectionShare.collection_id.in_([r.id for r in reads]))
            .order_by(models.SupplyCollectionShare.id)
        )
    ).scalars().all()
    by_rec: dict = {}
    if rows:
        names = {
            i: (n, s)
            for i, n, s in (
                await db.execute(
                    select(models.SupplyItem.id, models.SupplyItem.name, models.SupplyItem.spec)
                    .where(models.SupplyItem.id.in_({r.supply_item_id for r in rows}))
                )
            ).all()
        }
        for r in rows:
            n, s = names.get(r.supply_item_id, (None, None))
            by_rec.setdefault(r.collection_id, []).append({
                "supply_item_id": r.supply_item_id,
                "item_name": n,
                "item_spec": s,
                "weight": float(r.weight) if r.weight is not None else None,
                "share_amount": float(r.share_amount),
            })
    for r in reads:
        r.shares = by_rec.get(r.id, [])


@router.post("/{cid}/collections/{colid}/void", response_model=schemas.SupplyCollectionRead,
             summary="作废收款单（按分摊明细逐行回退 received_amount）")
async def void_collection(
    cid: int,
    colid: int,
    payload: schemas.VoidRequest,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(make_contract_dep("supply:write")),
):
    """**作废**一张收款单（R-0239）。通用语义见 `app/doc_void.py`、设计见方案 §13。

    与数量侧单据的关键差别：收款会**按比例分摊到多条明细**（`supply_collection_shares`），
    所以回退必须**逐行按份额扣**，不能把整笔减到单条明细上 —— 总额就算对得上，
    单行余额也已经错了（而单行余额正是 `supply_collection_guard` 的判据上限）。

    ⚠️ 历史单（2026-10-18 分摊表落库前，见 R-0234）：`shares` 为空但单据带归属明细
    ⇒ 退回归属明细整笔；两者都没有 ⇒ **拒绝作废**（不猜，猜错就污染余额）。
    金额回退会经 `amount_events` 差分触发器留负差分，telescoping 恒等式照旧成立。
    """
    contract = await db.get(models.SupplyContract, cid)
    if not contract:
        raise HTTPException(status_code=404, detail="供货合同不存在")
    c = await db.scalar(
        select(models.SupplyCollection).where(
            models.SupplyCollection.id == colid, models.SupplyCollection.contract_id == cid
        ).with_for_update()
    )
    if not c:
        raise HTTPException(status_code=404, detail="记录不存在")
    if c.voided_at is not None:  # 幂等：不再回退
        ret = schemas.SupplyCollectionRead.model_validate(c)
        await fill_collection_shares(db, [ret])
        return ret

    # 守卫：资金流向匹配引用（payment_matches 无作废机制 ⇒ 存在即阻断）
    pm = await db.scalar(
        select(func.count(models.PaymentMatch.id)).where(models.PaymentMatch.collection_id == colid)
    )
    if pm:
        raise HTTPException(
            status_code=400,
            detail="该收款单已被资金流向匹配引用，请先在匹配页移除相关匹配后再作废",
        )

    shares = (
        await db.execute(
            select(models.SupplyCollectionShare).where(
                models.SupplyCollectionShare.collection_id == colid
            )
        )
    ).scalars().all()
    # 回退对象**只认分摊明细**：create_collection 的两个分支（指定归属 / 全合同按占比）
    # 都会写 SupplyCollectionShare，所以没有份额行 = 数据异常，不是可兼容的历史形态。
    # ⚠️ 2026-11-09 删除「无份额时退回归属明细（c.supply_item_id, c.amount）」：
    #    那是给 2026-10-18 分摊表落库前的收款单用的，本项目无此类存量。
    if not shares:
        raise HTTPException(
            status_code=400,
            detail="该收款单没有分摊明细，无法确定回退对象；请先核对数据后再作废",
        )
    rows = [(s.supply_item_id, s.share_amount) for s in shares]

    await revert_amount_shares(
        db, rows, table="supply_items", column="received_amount", label="作废收款",
    )
    await mark_voided(db, c, c.collection_no,
                      reason=payload.reason, actor_id=current_user.id)
    await db.commit()
    await db.refresh(c)
    ret = schemas.SupplyCollectionRead.model_validate(c)
    await fill_collection_shares(db, [ret])
    return ret


@router.get("/{cid}/collections", response_model=List[schemas.SupplyCollectionRead],
            dependencies=[Depends(make_contract_dep("supply:read"))])
async def list_collections(cid: int,
                           response: Response,
                           limit: int = Query(200, ge=1, le=500, description="每页条数（S9：默认 200，最大 500，合同级明细放宽上限）"),
                           offset: int = Query(0, ge=0, description="偏移量"),
                           db: AsyncSession = Depends(get_db)):
    """S9 分页：默认 200 条/页，X-Total-Count 回传该合同全量数。"""
    rows = await paginate(
        db,
        select(models.SupplyCollection).where(models.SupplyCollection.contract_id == cid)
        .order_by(models.SupplyCollection.id.desc()),
        response=response, limit=limit, offset=offset,
    )
    rets = [schemas.SupplyCollectionRead.model_validate(c) for c in rows]
    await fill_creator(db, rets)  # 回填操作账号（username），供前端展示
    await fill_collection_shares(db, rets)  # 回充分摊明细（含设备名），供前端「分摊」弹窗
    return rets
