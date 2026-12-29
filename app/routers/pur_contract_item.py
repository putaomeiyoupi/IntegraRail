"""/purchase-contracts · 采购明细（新增 / 编辑 / 数量调整 / 删除）（R-0341：按域拆出）。"""
from decimal import Decimal

# R-0320：Decimal 与 float 直接比较会让 mypy 推断退化，也违反金额精度纪律（§⑱）
_EPS = Decimal("1e-9")
from typing import List
from fastapi import APIRouter, Depends, HTTPException, Response, Query
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..database import get_db
from .. import models, schemas
from ..contract_rules import ensure_item_edit, item_edit_state, item_edit_state_for
from ..contract_acl import (
    make_contract_dep,
    make_contract_item_dep,
)
from ..helpers import (
    assert_fresh,
    fill_creator,
    paginate,
    purchase_item_read,
    with_adjuster_name,
)
from ..rounding import reconcile_rounding, lock_contract_items
from ..number_checks import purchase_chain_guard
from ..unit_consistency import unit_issue
from .supply import _is_dedup_violation, _constraint_name, ITEM_DEDUP_CONSTRAINT_NAMES
# ⚠️ 刻意**不再**引入 _cate_key / _sync_import_categories：采购已取消四级分类，
#    导入去重口径收紧为「仅 material_id」，也不再同步分类主数据。
#    这两个函数在 supply.py 中原样保留，供货侧照常使用。


# 降级开关的定义处是叶子模块（2026-12-06 分层修复），不再经 purchase 再导出


from .pur_contract import (  # 明细查重与合同头同源（父模块）
    _assert_purchase_item_unique,
    _check_purchase_item_duplicate,
)

router = APIRouter(prefix="/purchase-contracts", tags=["采购合同管理"])


@router.post("/{cid}/items", response_model=schemas.PurchaseItemRead)
async def add_purchase_item(
    cid: int,
    payload: schemas.PurchaseItemCreate,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(make_contract_dep("purchase:write")),
):
    contract = await db.get(models.PurchaseContract, cid)
    if not contract:
        raise HTTPException(status_code=404, detail="采购合同不存在")
    mat = await db.get(models.Material, payload.material_id)
    if not mat:
        raise HTTPException(status_code=400, detail="物资不存在")
    # 单位口径（终局 A）：行单位必须 = 物料码库存单位
    issue = unit_issue(payload.unit, mat.unit, side="采购", code=mat.code)
    if issue:
        raise HTTPException(status_code=400, detail=issue)
    # 重复明细校验：添加前拦截（采购仅以『物资编码』唯一判定）
    await _check_purchase_item_duplicate(db, cid, payload)
    item = models.PurchaseItem(contract_id=cid, created_by=current_user.id, **payload.model_dump())
    db.add(item)
    # 🔴 审计 P5 A-1（2026-10-03）：与 supply 侧同款 —— `_check_purchase_item_duplicate`
    #   是**先查后插**，并发下拦不住 ⇒ 迁移 0071 加了 `uq_purchase_items_dedup`
    #   ((contract_id, material_id)，本表**无分类列**、键全非空 ⇒ 普通 UNIQUE)。
    #   撞约束时翻成 **409**（可重试），并按约束名甄别（见 supply._is_dedup_violation）。
    try:
        await db.flush()
    except IntegrityError as e:
        await db.rollback()
        if _is_dedup_violation(e):
            raise HTTPException(
                409,
                "禁止添加重复明细：该采购合同已存在相同物资的明细"
                "（并发提交所致，请刷新后查看）",
            ) from e
        raise
    await reconcile_rounding(db, "purchase", cid, created_by=current_user.id)
    await db.commit()
    await db.refresh(item)
    ret = purchase_item_read(item)
    assert ret is not None, "purchase_item_read 对刚 refresh 的明细不会返回 None"
    # 新明细恒无下游（累计 0、无匹配）⇒ 状态只看合同是否已关闭。
    ret.edit_state = item_edit_state(
        side="purchase", item=item, contract_status=contract.status
    )
    await fill_creator(db, [ret])  # 回填创建人（username），供前端展示
    return ret


@router.patch("/items/{item_id}", response_model=schemas.PurchaseItemRead)
async def update_purchase_item(
    item_id: int,
    payload: schemas.PurchaseItemUpdate,
    db: AsyncSession = Depends(get_db),
    current: models.User = Depends(make_contract_item_dep("purchase:write", item_model=models.PurchaseItem)),
):
    item = await db.get(models.PurchaseItem, item_id)
    if not item or item.deleted_at is not None:
        raise HTTPException(status_code=404, detail="明细不存在")
    # 🔴 2026-10-28 并发审计 B1：守卫读累计量，而累计量由下单/到货在行锁内更新 ⇒ 此处必须
    #    同序加锁（按 id 锁全合同），否则可写出 planned_qty < ordered_qty 的坏数据。
    await lock_contract_items(db, "purchase", item.contract_id)
    await db.refresh(item)
    # 乐观并发（B2）：refresh 后比 updated_at，避免按旧快照覆盖别人刚改的字段。
    assert_fresh(item, payload.expected_updated_at, label="该明细")
    data = payload.model_dump(exclude_unset=True)
    data.pop("expected_updated_at", None)   # 不是列
    # P3 编辑边界（R-0231）：判「这行还能改什么」再动库，与供货侧同一函数同一口径。
    state = await item_edit_state_for(db, side="purchase", item=item)
    ensure_item_edit(side="purchase", item=item, state=state, data=data)
    material_changed = "material_id" in data and data["material_id"] != item.material_id
    if material_changed:
        if not await db.get(models.Material, data["material_id"]):
            raise HTTPException(status_code=400, detail="物资不存在")
        await _assert_purchase_item_unique(db, item.contract_id, data["material_id"])
    # 单位口径（终局 A）：按**写后最终值**判（可能同时换了物资与单位）
    _mat = await db.get(models.Material, data.get("material_id", item.material_id))
    issue = unit_issue(
        data.get("unit", item.unit), _mat.unit if _mat is not None else None,
        side="采购", code=_mat.code if _mat is not None else None,
    )
    if issue:
        raise HTTPException(status_code=400, detail=issue)
    # 计划数量变更时自动记入调整日志
    if "planned_qty" in data and data["planned_qty"] != item.planned_qty:
        db.add(models.PurchaseQtyAdjustment(
            item_id=item.id, old_qty=item.planned_qty, new_qty=data["planned_qty"],
            reason="明细编辑调整", adjusted_by=current.id,
        ))
    # 数字逻辑关系检查：计划量 ≥ 已下单 ≥ 已到货，且 已计价 ≤ 计划量。
    # 累计列（ordered_qty / arrived_qty / priced_qty）只读、不在 schema 内，
    # 此处取明细当前值参与校验，确保 planned_qty 只能改到「不小于既有累计」的范围。
    await purchase_chain_guard(
        data.get("planned_qty", item.planned_qty),
        item.ordered_qty,
        item.arrived_qty,
        item.priced_qty,
    )
    for k, v in data.items():
        setattr(item, k, v)
    try:
        await db.flush()
    except IntegrityError as e:
        # F6：采购无分类列 ⇒ 撞 `uq_purchase_items_dedup` 只可能是「本次换物资撞同合同已有物资」
        # （若本次没换物资，那就是并发窗口）⇒ 400 / 409 分流，文案与成因对应。
        await db.rollback()
        name = _constraint_name(e)
        if name in ITEM_DEDUP_CONSTRAINT_NAMES and material_changed:
            raise HTTPException(
                400,
                "该物资已存在：同一采购合同下不能有两条相同物资的明细"
                "（本次更换物资与之冲突，请换物资）。",
            ) from e
        if _is_dedup_violation(e):
            raise HTTPException(409, "并发提交所致，请刷新后查看") from e
        raise
    await reconcile_rounding(db, "purchase", item.contract_id, created_by=current.id)
    await db.commit()
    await db.refresh(item)
    ret = purchase_item_read(item)
    assert ret is not None, "purchase_item_read 对刚 refresh 的明细不会返回 None"
    ret.edit_state = state  # 与写前判定同源（数据变了就不许写，故写成功后状态不变）
    await fill_creator(db, [ret])  # 回填创建人（username），供前端展示
    return ret


# ------------------------- 下单 -------------------------
@router.post("/items/{item_id}/adjust", response_model=schemas.PurchaseItemRead, summary="采购明细调整（数量/税率，带审计日志）")
async def adjust_purchase_qty(
    item_id: int,
    payload: schemas.PurchaseQtyAdjustmentCreate,
    db: AsyncSession = Depends(get_db),
    current: models.User = Depends(make_contract_item_dep("purchase:write", item_model=models.PurchaseItem, block_if_closed=True)),
):
    item = await db.get(models.PurchaseItem, item_id)
    if not item or item.deleted_at is not None:
        raise HTTPException(status_code=404, detail="明细不存在")
    # 🔴 2026-10-28 并发审计 B1：见 update_purchase_item 同名注释。
    await lock_contract_items(db, "purchase", item.contract_id)
    await db.refresh(item)
    # 乐观并发（B2）：绝对数量/税率提交，最怕基于旧快照覆盖。
    assert_fresh(item, payload.expected_updated_at, label="该明细")
    # 与供货侧 adjust_supply_qty 同口径（2026-10-17 税率维度接入）：只给实际发生
    # 变化的维度记审计行/改值；均无变化时 400。
    qty_changed = payload.new_qty is not None and Decimal(str(payload.new_qty)) != item.planned_qty
    tax_changed = payload.new_tax_rate is not None and Decimal(str(payload.new_tax_rate)) != item.tax_rate
    if not qty_changed and not tax_changed:
        raise HTTPException(status_code=400, detail="数量与税率均无变化")
    # 数字逻辑关系检查：下调计划量时不得破坏已下单/已到货/已计价
    if qty_changed:
        await purchase_chain_guard(
            payload.new_qty, item.ordered_qty, item.arrived_qty, item.priced_qty,
        )
    db.add(models.PurchaseQtyAdjustment(
        item_id=item.id,
        old_qty=item.planned_qty if qty_changed else None,
        new_qty=payload.new_qty if qty_changed else None,
        old_tax_rate=item.tax_rate if tax_changed else None,
        new_tax_rate=payload.new_tax_rate if tax_changed else None,
        reason=payload.reason, adjusted_by=current.id,
    ))
    if qty_changed:
        item.planned_qty = Decimal(str(payload.new_qty))
    if tax_changed:
        item.tax_rate = Decimal(str(payload.new_tax_rate))
    await db.flush()
    await reconcile_rounding(db, "purchase", item.contract_id, created_by=current.id)
    await db.commit()
    await db.refresh(item)
    _mat = await db.get(models.Material, item.material_id)
    ret = purchase_item_read(item)
    assert ret is not None, "purchase_item_read 对刚 refresh 的明细不会返回 None"
    # 编辑边界：调整端点不改该状态（本端点是 flowed 明细改数量/税率的合法通道）。
    ret.edit_state = await item_edit_state_for(db, side="purchase", item=item)
    await fill_creator(db, [ret])  # 回填创建人（username），供前端展示
    return ret


@router.get("/items/{item_id}/adjustments", response_model=List[schemas.PurchaseQtyAdjustmentRead],
            dependencies=[Depends(make_contract_item_dep("purchase:read", item_model=models.PurchaseItem))])
async def list_purchase_adjustments(item_id: int,
                                    response: Response,
                                    limit: int = Query(200, ge=1, le=500, description="每页条数（S9：默认 200，最大 500，合同级明细放宽上限）"),
                                    offset: int = Query(0, ge=0, description="偏移量"),
                                    db: AsyncSession = Depends(get_db)):
    """某明细的调整流水（数量/税率，倒序），「调整人」返回账号名而非裸 user_id。

    ⚠️ 2026-10-17 起一行可含数量变更、税率变更或两者：``old_qty/new_qty`` 与
       ``old_tax_rate/new_tax_rate`` 均可空，读取侧按 ``is not None`` 判别，勿把 NULL 当 0。

    与供货侧 supply.list_adjustments 同口径：selectinload 预加载 adjusted_by_user，
    再由 with_adjuster_name 回填 adjusted_by_username。

    S9 分页：默认 200 条/页，X-Total-Count 回传该明细全量数。
    """
    rows = await paginate(
        db,
        select(models.PurchaseQtyAdjustment).where(models.PurchaseQtyAdjustment.item_id == item_id)
        .options(selectinload(models.PurchaseQtyAdjustment.adjusted_by_user))
        .order_by(models.PurchaseQtyAdjustment.id.desc()),
        response=response, limit=limit, offset=offset,
    )
    return [
        with_adjuster_name(schemas.PurchaseQtyAdjustmentRead, a)
        for a in rows
    ]


# ------------------------- 明细删除（进度核验 + 关联记录严格拦截） -------------------------
@router.delete("/items/{item_id}", dependencies=[Depends(make_contract_item_dep("purchase:write", item_model=models.PurchaseItem, block_if_closed=True))])
async def delete_purchase_item(item_id: int, db: AsyncSession = Depends(get_db)):
    """软删采购明细（0097 / R-0232 P2：主语义=软删，不物理删；与供货侧同口径）。

    软删前提（DEC-4：累加列全 0 + 无下游关联）与旧物理删守卫完全一致，仅把
    ``db.delete`` 换成 ``deleted_at=now()``；`uq_purchase_items_dedup` 部分唯一让位
    ⇒ 软删后可重加同物资明细。DB 层兜底：``trg_block_dirty_delete`` 触发器。
    """
    item = await db.get(models.PurchaseItem, item_id)
    if not item or item.deleted_at is not None:
        raise HTTPException(status_code=404, detail="明细不存在")
    # 进度核验（删除前置）：采购明细无「已移交」字段，故核验
    # 「已下单 / 已到货 / 已计价数量 / 已付金额」必须全为 0。
    # 任一不为 0 即说明已产生业务流转，删除会破坏 下单→到货→付款→计价 的追溯链，故拦截。
    _blocked = []
    if abs(Decimal(str(item.ordered_qty or 0))) > _EPS:
        _blocked.append("已下单")
    if abs(Decimal(str(item.arrived_qty or 0))) > _EPS:
        _blocked.append("已到货")
    if abs(Decimal(str(item.priced_qty or 0))) > _EPS:
        _blocked.append("已计价数量")
    if abs(Decimal(str(item.paid_amount or 0))) > _EPS:
        _blocked.append("已付金额")
    if _blocked:
        raise HTTPException(
            status_code=400,
            detail=f"该明细存在业务进度（{('、'.join(_blocked))} 不为 0），不可删除。"
                   f"请先清理对应的下单/到货/付款/计价记录，或将相关数量/金额调整归零后再删除。",
        )
    # 关联业务记录检查：仅拦截「真正代表跨对象业务流转」的记录（下单/到货/付款/供需匹配）。
    # 数量调整日志(PurchaseQtyAdjustment)是本明细自身的审计轨迹，外键为 ondelete=CASCADE，
    # 会随明细一并删除，不属于需保护的独立业务对象，故不拦截（否则任何调整过的明细都无法删）。
    related = (
        (models.PurchaseOrder, models.PurchaseOrder.item_id),
        (models.PurchaseArrival, models.PurchaseArrival.item_id),
        (models.PurchasePayment, models.PurchasePayment.purchase_item_id),   # 付款表外键列名为 purchase_item_id
    )
    for model, column in related:
        if await db.scalar(select(model).where(column == item_id)):
            raise HTTPException(
                status_code=400,
                detail="该明细已有关联的下单/到货/付款/匹配记录，请先清理关联再删除",
            )
    # 签收记录挂在到货单上，通过本明细的 arrival 间接关联，需单独检查
    # （镜像供货侧 delete_supply_item 对 TransferRecord 的同款检查）
    if await db.scalar(
        select(models.PurchaseSignoff).where(
            models.PurchaseSignoff.arrival_id.in_(
                select(models.PurchaseArrival.id).where(models.PurchaseArrival.item_id == item_id)
            )
        )
    ):
        raise HTTPException(
            status_code=400,
            detail="该明细已有关联的签收记录，请先清理关联再删除",
        )
    # 软删（0097 / R-0232）：与供货侧同口径 —— 行保留、读路径过滤、dedup 部分唯一让位。
    item.deleted_at = func.now()
    await db.flush()
    # 软删行退出「合同总额 vs Σ明细展示」口径，尾差按剩余在用明细重算。
    await reconcile_rounding(db, "purchase", item.contract_id)
    await db.commit()
    return {"ok": True, "deleted": item_id}


# ------------------------- 计价申请（累计已计价数量） -------------------------
