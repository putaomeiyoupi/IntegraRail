"""供货 · 供货合同与明细（R-0336 4B：从 supply.py 按域拆出）。"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal

# R-0320：Decimal 与 float 直接比较会让 mypy 推断退化，也违反金额精度纪律（§⑱）
from typing import List
from fastapi import APIRouter, Depends, HTTPException, Request, Query, Response
from sqlalchemy import func, or_, select, update as sa_update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ..database import begin_snapshot_read, get_db
from ..deps import get_current_user
from .. import models, schemas, number_checks
from ..constants import CONTRACT_CLOSED, CONTRACT_DRAFT
from ..contract_rules import (
    ensure_contract_edit,
    ensure_contract_write,
    ensure_item_edit,
    ensure_tax_rate_edit,
    item_edit_state,
    item_edit_state_for,
)
from ..permissions import require_permission, require_any, has_permission, ADMIN_CODE
from ..contract_acl import (
    require_contract_permission,
    ContractType,
    make_contract_dep,
    make_contract_item_dep,
    get_user_contract_perms,
    contract_is_visible,
    effective_contract_codes,
    contract_has_code,
)
from ..contract_acl_service import delete_contract_cascade_permissions
from ..print_guard import refuse_if_printed
from ..helpers import (
    assert_fresh,
    code_natural_order,
    fill_creator,
    like_contains,
    paginate,
    paginate_rows,
    with_adjuster_name,
)
from ..rounding import _exact_total, reconcile_rounding, lock_contract_items, display_line_amount
from ..system_trees import stage_contract_tree_and_leaf, contract_leaf
from ..number_checks import supply_chain_guard
from ..unit_consistency import unit_issue
from ..numbering_alloc import allocate_no, release_no  # 编号分配/回收（S15 下沉；release_no 见 R-0229）
from ..cate_levels import CATE_FIELDS, CATE_LABELS, cate_key, cate_values

from .supply import (
    _EPS, _build_supply_contract_reads_batch, _cate_key, _constraint_name,
    _is_dedup_violation, _sync_import_categories, build_supply_contract_read,
)

router = APIRouter(prefix="/supply-contracts", tags=["供货合同管理"])


@router.get("", response_model=List[schemas.SupplyContractRead])
async def list_supply_contracts(
    request: Request,
    response: Response,
    user: models.User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    limit: int = Query(200, ge=1, le=1000, description="每页条数（S9 评审 A 方案：默认 200，不再支持缺省全量）"),
    offset: int = Query(0, ge=0, description="跳过条数"),
    q: str = Query("", description="搜索：合同编号 / 外部编号 / 客户名称（不区分大小写，包含匹配）"),
):
    """列出供货合同：仅需登录，按 effective 合同级 read 过滤（F-001 修复）。

    - 不再要求全局 ``supply:read``（否则 GRANT-only 用户看不到其被 GRANT 的合同，违反 A-AC5）。
    - 被 DENY 的合同不出现；仅有合同级 GRANT（无全局 read）也纳入；super-admin 直通全部。
    - 复用 ``contract_is_visible``（底层即 ``effective_contract_codes``）。
    - 审计 P2：富化改走 ``_build_supply_contract_reads_batch`` 批量预加载
      （items/materials/customers IN 批量 + applied/received GROUP BY 聚合），
      列表查询数从 O(合同数×5) 降为固定 ~6 条，消除原 N+1。
    - 审计 P2 分页：可选 ``?limit=&offset=``。S9 评审 A 方案：limit **默认 200**
      （旧契约「缺省返回全量」废除，防全表回包）；可见合同总数经 ``X-Total-Count``
      响应头暴露。分页在内存过滤**之后**切片（合同级 ACL 的 effective 集合无法
      下推 SQL，正确性优先于扫描量）。
    - ``q``（2026-10-27）：合同号 / 外部编号 / 客户名称的包含匹配，**在 SQL 侧先过滤**
      ⇒ 传到内存的行数已经是搜索后的集合，`X-Total-Count` 自然等于「搜索 + 可见」的条数。
      ⚠️ 只匹配列表里看得到的三个字段（客户编码不在列表展示，不参与）。
    """
    perms_map = await get_user_contract_perms(request, user, db)
    is_super = has_permission(user, ADMIN_CODE)
    stmt = select(models.SupplyContract).order_by(models.SupplyContract.id.desc())
    kw = (q or "").strip()
    if kw:
        pat = like_contains(kw)
        stmt = stmt.join(
            models.Customer, models.Customer.id == models.SupplyContract.customer_id
        ).where(
            or_(
                models.SupplyContract.contract_no.ilike(pat, escape="\\"),
                models.SupplyContract.external_no.ilike(pat, escape="\\"),
                models.Customer.name.ilike(pat, escape="\\"),
            )
        )
    contracts = (await db.execute(stmt)).scalars().all()

    def _visible(c):
        return contract_is_visible(user.permissions or [], perms_map, ContractType.SUPPLY, c.id, is_super_admin=is_super)

    # 「(可选 SQL 搜索) → 内存 ACL 过滤 → 切片」：capacity 按本次实际读到的行数，
    # X-Total-Count 按「可见（且命中搜索）」数 —— 前端按它翻页。
    page = paginate_rows(contracts, response=response, limit=limit, offset=offset,
                         capacity_name="supply_contracts", predicate=_visible)
    reads = await _build_supply_contract_reads_batch(db, page)
    # 逐行写权限（2026-11-13）：`can_write` 必须按**合同**算 —— 全局 supply:write 被本合同
    # DENY 时为 False；仅本合同 GRANT（全局无码）时为 True。与各写端点逐字同源。
    for c in page:
        reads[c.id].can_write = contract_has_code(
            user, perms_map, ContractType.SUPPLY, c.id, "supply:write",
        )
    return [reads[c.id] for c in page]


@router.post("", response_model=schemas.SupplyContractRead)
async def create_supply_contract(
    payload: schemas.SupplyContractCreate,
    db: AsyncSession = Depends(get_db),
    current: models.User = Depends(require_permission("supply:write")),
):
    if not await db.get(models.Customer, payload.customer_id):
        raise HTTPException(status_code=400, detail="客户不存在")
    # 审计 P2-#6（保守 A）：建合同同样要过日期一致性（expiry < effective 的合同
    # 一旦建成，之后只要不编辑就永远没人拦它）；状态无「迁移」可言，current 传 None。
    ensure_contract_write(
        owner_label="供货",
        final_status=payload.status,
        final_effective_date=payload.effective_date,
        final_expiry_date=payload.expiry_date,
    )
    # 合同编号由系统分配（必填、不可改）：payload 里已无 contract_no，故原「合同编号已存在」
    # 查重分支已成死代码并被删除——自动分配天然唯一，兜底靠 contract_no 的 unique 约束。
    # ⚠️ 并发不变量：allocate_no 抢到的行锁要持有到下方唯一的 commit()，
    #    本函数从这里到 await db.commit() 之间只有 db.get 只读查询与 db.add/flush，
    #    **严禁**插入任何额外的 commit()/rollback()，否则行锁提前释放、互斥失效。
    contract_no = await allocate_no(db, "SC")
    contract = models.SupplyContract(
        contract_no=contract_no,
        # 空值归一：库中「空」只有 NULL 一种形态，避免 "" 与 NULL 并存
        external_no=(payload.external_no or "").strip() or None,
        customer_id=payload.customer_id,
        sign_date=payload.sign_date,
        effective_date=payload.effective_date,
        expiry_date=payload.expiry_date,
        status=payload.status,
        remark=payload.remark,
        created_by=current.id,
    )
    db.add(contract)
    await db.flush()
    # 🔴 审计 P5 A-1（2026-10-03 补）：**批量建合同**这条路径原先**完全没有判重**
    #   ⇒ 同一份 items 里出现两条「相同物资 + 相同分类」一直能落库；
    #   而 `POST /{cid}/items`（逐条加）走 `_check_supply_item_duplicate` ⇒ 两套口径矛盾。
    #   业务已拍板「同一合同不允许两条相同物资+相同分类的明细」⇒ 本路径补齐。
    #   ⚠️ 只比**本次 payload 内部**（新建合同时库内必然为空）。
    #   ⚠️ 键复用 `cate_key`（空串与 None 等价）⇒ 与逐条路径、Excel 导入**三处一致**。
    #   ⚠️ 判重放在**插入前**：重复时不产生任何待回滚的行，错误也更贴近用户。
    #   ⚠️ 与 DB 唯一约束（迁移 0071 `uq_supply_items_dedup`，NULLS NOT DISTINCT）配套：
    #      应用层给友好文案，约束只兜**并发**窗口。
    seen_batch: set = set()
    for it in payload.items:
        k = _cate_key(it.material_id, cate_values(it))
        if k in seen_batch:
            raise HTTPException(
                status_code=400,
                detail="同一合同内不允许出现两条「相同物资 + 相同分类」的明细"
                       f"（物资 id={it.material_id}）",
            )
        seen_batch.add(k)
    for it in payload.items:
        if not await db.get(models.Material, it.material_id):
            raise HTTPException(status_code=400, detail=f"物资不存在: id={it.material_id}")
        db.add(models.SupplyItem(contract_id=contract.id, created_by=current.id, **it.model_dump()))
    # 尾差对账（A-1 形态 2）：flush 让 Computed line_amount 生成后，末行补差 ±0.01 并写审计
    await db.flush()
    await reconcile_rounding(db, "supply", contract.id, created_by=current.id)
    # 初始签订金额基线：只在创建时写一次；之后的清单调整只改执行金额（读侧实时算）。
    _signed_items = (await db.execute(
        select(models.SupplyItem).where(
            models.SupplyItem.contract_id == contract.id,
            models.SupplyItem.deleted_at.is_(None),
        )
    )).scalars().all()
    contract.signed_amount = _exact_total(_signed_items)
    # D-19：合同树同步——同事务暂存「合同/供货合同/{contract_no}」叶，随本 commit 一并提交。
    # ⚠️ 必须放在最终 commit 前且本函数内不提前 commit（allocate_no 行锁互斥约束），
    #     stage 版 flush 若撞唯一约束会把合同创建整个回滚（编号唯一，实际不会撞）。
    await stage_contract_tree_and_leaf(db, "供货合同", contract_no)
    await db.commit()
    # 创建时还会补写签订金额（一次 UPDATE），必须回读后再出响应：
    # 否则响应里的 updated_at 是内存值、库内是另一个值，乐观并发首次编辑就 409。
    await db.refresh(contract)
    read = await build_supply_contract_read(db, contract)
    read.can_write = True  # 本端点要求 supply:write，创建者必然可写
    return read


@router.get("/options/customers", dependencies=[Depends(require_any("supply:read", "supply:write"))])
async def supply_customer_options(
    q: str = Query("", description="按编码/名称模糊搜索"),
    limit: int = Query(500, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
):
    """供货合同新建/编辑的客户最小候选（WP11-B：纯合同账号不依赖 party:read）。

    仅返回启用客户的 `id / code / name`；合同写权限校验仍由合同端点自身负责。
    ⚠️ 必须定义在 `/supply-contracts/{cid}` 路径参数路由之前（否则 `options` 会被当成 cid）。
    """
    stmt = select(models.Customer).where(models.Customer.is_active.is_(True))
    kw = (q or "").strip()
    if kw:
        pat = like_contains(kw)
        stmt = stmt.where(or_(
            models.Customer.code.ilike(pat, escape="\\"),
            models.Customer.name.ilike(pat, escape="\\"),
        ))
    rows = (await db.execute(
        stmt.order_by(*code_natural_order(models.Customer.code)).limit(limit)
    )).scalars().all()
    return [{"id": int(c.id), "code": c.code, "name": c.name} for c in rows]


@router.get("/{cid}", response_model=schemas.SupplyContractRead)
async def get_supply_contract(
    cid: int,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(require_contract_permission("supply:read", ContractType.SUPPLY)),
    perms_map: dict = Depends(get_user_contract_perms),
):
    # 单快照读（2026-10-28 审计 B6）：详情由「合同头 + 明细 + 物资 + 收款/计价聚合」多条
    # 查询拼成，READ COMMITTED 下可能跨快照 ⇒ 金额自相矛盾。这里统一切 REPEATABLE READ。
    await begin_snapshot_read(db)
    c = await db.get(models.SupplyContract, cid)
    if not c:
        raise HTTPException(status_code=404, detail="供货合同不存在")
    read = await build_supply_contract_read(db, c)
    # 详情页的写入口显隐依据（同列表口径；进入详情不一定经过列表，故此处再算一次）
    read.can_write = contract_has_code(
        user, perms_map, ContractType.SUPPLY, cid, "supply:write",
    )
    return read


@router.patch("/{cid}", response_model=schemas.SupplyContractRead)
async def update_supply_contract(
    cid: int,
    payload: schemas.SupplyContractUpdate,
    db: AsyncSession = Depends(get_db),
    _=Depends(require_contract_permission("supply:write", ContractType.SUPPLY)),
):
    # 行锁（2026-10-28 并发审计 B2）：合同头是「读状态 → 校验状态机/日期 → 写」，
    # 两个管理员同时改状态时，不加锁会各自基于同一旧状态通过校验，最终跳到非法组合。
    c = (
        await db.execute(
            select(models.SupplyContract)
            .where(models.SupplyContract.id == cid)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if not c:
        raise HTTPException(status_code=404, detail="供货合同不存在")
    # 乐观并发（2026-10-28 审计 B2）：行锁只保证两条请求串行，不保证「你看到的是最新版」。
    # 客户端若回传打开表单时的 updated_at，与库内不一致就 409，而不是静默覆盖别人的修改。
    assert_fresh(c, payload.expected_updated_at, label="该供货合同")
    data = payload.model_dump(exclude_unset=True)
    data.pop("expected_updated_at", None)   # 不是列，别让它走到 setattr
    # B4-14：改挂的客户必须存在（不存在直接 400，不让 FK 抛 500/IntegrityError）
    if data.get("customer_id") is not None and await db.get(models.Customer, data["customer_id"]) is None:
        raise HTTPException(status_code=400, detail="所选客户不存在")
    # 审计 P2-#6（保守 A）：先校验再落库。传**合并后的最终值** —— 只看入参放不住
    # 「入参单看都合法、与库内现值组合起来非法」的形态（如只传 effective_date，
    # 而库里 expiry_date 比它还早）。
    ensure_contract_write(
        owner_label="供货",
        current_status=c.status,
        final_status=data.get("status", c.status),
        final_effective_date=data.get("effective_date", c.effective_date),
        final_expiry_date=data.get("expiry_date", c.expiry_date),
    )
    # P3 编辑边界（R-0231）：状态之外，按「字段组 × 状态 / 有无下游」再判一层。
    # 只对**实际变化**的字段生效（整表回传未改字段一律放行，见 contract_rules._value_changed）。
    await ensure_contract_edit(db, side="supply", contract=c, data=data)
    for k, v in data.items():
        setattr(c, k, v)
    await db.commit()
    read = await build_supply_contract_read(db, c)
    read.can_write = True  # 本端点要求 supply:write（合同级）
    return read


@router.patch("/{cid}/tax-rate", response_model=schemas.SupplyContractRead,
              summary="合同税率批量同步到全部明细（单事务）")
async def set_supply_tax_rate(
    cid: int,
    payload: schemas.ContractTaxRateIn,
    db: AsyncSession = Depends(get_db),
    _=Depends(require_contract_permission("supply:write", ContractType.SUPPLY)),
):
    """把合同税率一次性写入全部明细（2026-10-28 并发审计 B4）。

    为什么需要独立端点：前端原先循环 N 次 ``PATCH /items/{id}``，每条都触发
    ``reconcile_rounding`` 对**全合同** ``FOR UPDATE`` ⇒ O(N²) 行锁；且中途失败
    （网络中断 / 某条 500）会留下「合同头已改、明细只改了一半」的**半套税率**。

    本端点 = 一条 ``UPDATE ... WHERE contract_id``（DB 内一次性完成）+ 一次尾差对账 +
    一次 commit ⇒ 全有或全无，且锁只有一轮。
    """
    c = (
        await db.execute(
            select(models.SupplyContract)
            .where(models.SupplyContract.id == cid)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if not c:
        raise HTTPException(status_code=404, detail="供货合同不存在")
    # 乐观并发（B2）：批量改税率会覆盖全部明细，基于旧快照提交的代价最大，必须校验。
    assert_fresh(c, payload.expected_updated_at, label="该供货合同")
    # 🔴 P3 编辑边界（R-0231）：本端点**一条 UPDATE 改合同头 + 全部明细**并触发
    #    reconcile_rounding 重算尾差 ⇒ 它是「有下游后改税率」最省事的旁路。
    #    守卫与单条 PATCH 共用 contract_rules.tax_rate_locked_reason（同一判据，不复制 if）：
    #    closed / 有下游 ⇒ 400 指向「调整」；税率无实际变化 ⇒ 放行（no-op）。
    await ensure_tax_rate_edit(db, side="supply", contract=c, new_tax_rate=payload.tax_rate)
    # R-0320：同上，float → NUMERIC 经 str（税率参与金额计算，精度不能丢）
    c.tax_rate = Decimal(str(payload.tax_rate))
    await db.execute(
        sa_update(models.SupplyItem)
        .where(models.SupplyItem.contract_id == cid)
        .values(tax_rate=payload.tax_rate)
    )
    await reconcile_rounding(db, "supply", cid)
    await db.commit()
    read = await build_supply_contract_read(db, c)
    read.can_write = True  # 本端点要求 supply:write（合同级）
    return read


@router.delete("/{cid}")
async def delete_supply_contract(
    cid: int,
    db: AsyncSession = Depends(get_db),
    current: models.User = Depends(require_contract_permission("supply:write", ContractType.SUPPLY)),
):
    c = await db.get(models.SupplyContract, cid)
    if not c:
        raise HTTPException(status_code=404, detail="供货合同不存在")
    # 守卫 0（P0/R-0228）：本合同下任何单据打印过，就不许删合同 —— 删合同会级联掉单据，
    # 单号被回收后与纸面冲突。合同级查 print_logs（套打也写同一 contract_id）。
    await refuse_if_printed(
        db, label=f"供货合同 {c.contract_no}", contract_type="supply", contract_id=cid
    )
    # 状态守卫：仅 draft / closed 可删除（活跃合同不允许误删）
    if c.status not in (CONTRACT_DRAFT, CONTRACT_CLOSED):
        raise HTTPException(status_code=400, detail="仅 draft/closed 状态的合同可删除")
    items = (
        await db.execute(select(models.SupplyItem).where(models.SupplyItem.contract_id == cid))
    ).scalars().all()
    item_ids = [i.id for i in items]
    # 关联业务记录检查：避免误删导致审计/追溯数据丢失（与物资删除策略一致）
    if await db.scalar(select(models.SupplyShipment).where(models.SupplyShipment.contract_id == cid)):
        raise HTTPException(status_code=400, detail="该合同已存在发货/到货跟踪记录，无法删除（请先清理相关物流记录）")
    if await db.scalar(select(models.SupplyCollection).where(models.SupplyCollection.contract_id == cid)):
        raise HTTPException(status_code=400, detail="该合同已存在收款记录，无法删除（请先清理相关收款记录）")
    if await db.scalar(select(models.PricingApply).where(models.PricingApply.contract_id == cid)):
        raise HTTPException(status_code=400, detail="该合同存在计价申请记录，无法删除（请先清理相关计价记录）")
    if await db.scalar(select(models.TransferRecord).where(models.TransferRecord.contract_id == cid)):
        raise HTTPException(status_code=400, detail="该合同已存在移交记录，无法删除（请先清理相关移交记录）")
    if item_ids:
        if await db.scalar(select(models.SupplyQtyAdjustment).where(models.SupplyQtyAdjustment.item_id.in_(item_ids))):
            raise HTTPException(status_code=400, detail="该合同明细存在数量调整记录，无法删除（请先清理相关记录）")
    # D-19：合同树同步——删除前检查「合同/供货合同/{contract_no}」叶是否被资料库附件挂载。
    # 有挂载 → 拒绝删合同（附件标签 FK RESTRICT 语义，用户拍板）；无挂载 → 同事务暂存删叶。
    leaf = await contract_leaf(db, "供货合同", c.contract_no)
    if leaf is not None:
        tagged = (await db.execute(
            select(models.AttachmentTag.attachment_id).where(models.AttachmentTag.tag_id == leaf.id).limit(1)
        )).first()
        if tagged:
            raise HTTPException(
                status_code=400,
                detail="该合同在资料库「合同」树下的标签已被附件引用，无法删除（请先在归档管理中移除相关附件标签）",
            )
        await db.delete(leaf)
    # 登记表（R-0229）：删合同前回收合同号（未打印才生效；同事务，失败一起回滚）
    if c.contract_no:
        await release_no(db, c.contract_no)
    # ORM 级联删除明细 items（cascade="all, delete-orphan"）
    await db.delete(c)
    # 显式级联清合同级权限行（无原生 FK，必须手动清，避免孤儿权限）
    await delete_contract_cascade_permissions(db, ContractType.SUPPLY, cid, current.id)
    await db.commit()
    return {"ok": True, "deleted": cid}




#: 判重唯一约束名（迁移 0071）。**改这里必须同步改迁移**（守卫会核对两处一致）。
DEDUP_CONSTRAINT_NAMES = frozenset({
    "uq_supply_items_dedup",
    "uq_purchase_items_dedup",
    "uq_pricing_applies_period",
    # ⚠️ 采购侧计价申请是**独立的一张表** ⇒ 约束名也不同（首版漏了它，
    #    等于采购侧的并发重复期数没兜住）。见迁移 0071 的同名说明。
    "uq_purchase_pricing_applies_period",
})

#: 明细「同物资 + 分类」判重约束（与计价期数键分开 —— 只有这两条撞键才该按
#: 「换物资 / 改分类」分流文案；计价期数键与本端点无关）。
ITEM_DEDUP_CONSTRAINT_NAMES = frozenset({
    "uq_supply_items_dedup",
    "uq_purchase_items_dedup",
})




async def _assert_supply_item_unique(
    db: AsyncSession, cid: int, material_id: int, cate_vals
) -> None:
    """判重**核心**：同合同内「各级分类 + 物资」组合一致即重复（None 与空串等价）。

    ⚠️ 新增（``_check_supply_item_duplicate``）与换物资（``update_supply_item``）**共用本函数**，
    口径与 ``_cate_key`` / Excel 导入三处必须一致（层级容量见 app/cate_levels.py）。
    换物资时本函数只会与**其它**明细比较（自身 material_id 已不同），不会自撞。
    """
    mat = await db.get(models.Material, material_id)
    new_vals = tuple(cate_vals)
    # ⚠️ 0097（R-0232）：判重只对**在用**明细生效 —— `deleted_at IS NOT NULL` 的软删行
    #   不参与判重（DB 侧 `uq_supply_items_dedup` 已同步改部分唯一 WHERE deleted_at IS NULL，
    #   两侧口径必须一致，否则应用层拦住、DB 放行的精神分裂）。
    existing = await db.scalars(
        select(models.SupplyItem).where(
            models.SupplyItem.contract_id == cid,
            models.SupplyItem.deleted_at.is_(None),
        )
    )
    for it in existing:
        if it.material_id != material_id:
            continue
        if tuple((v or "") for v in cate_values(it)) == tuple((v or "") for v in new_vals):
            picked = "、".join(
                f"{label}「{val or '（空）'}」" for label, val in zip(CATE_LABELS, new_vals)
            )
            raise HTTPException(
                status_code=400,
                detail=(
                    f"禁止添加重复明细：物资编码「{mat.code if mat else material_id}」与{picked}"
                    f"的组合已存在，请勿重复添加。"
                ),
            )


async def _check_supply_item_duplicate(
    db: AsyncSession, cid: int, payload: schemas.SupplyItemCreate
) -> None:
    """添加供货明细前的重复校验（添加操作执行前拦截）。

    判定口径：同一合同内，『各级分类（cate1..cateN）+ 物资编码』组合完全一致即视为重复项。
    物资编码经 material_id 唯一对应；各级分类 None 与空串统一视为「未选」等价。

    ⚠️ 本函数与 ``_cate_key`` / ``import_supply_items`` 的判重口径**必须三处同步**
    （层级容量见 app/cate_levels.py）。任一处漏改 ⇒ 「Excel 导入」与「手工新增」的判重
    结果不一致，且是**静默**不一致（不抛错，只是重复明细漏拦或误拦）。

    实现已下沉到 ``_assert_supply_item_unique``（P3 换物资复用同一口径），本函数保留为
    「新增路径」的语义入口。
    """
    await _assert_supply_item_unique(db, cid, payload.material_id, cate_values(payload))


@router.post("/{cid}/items", response_model=schemas.SupplyItemRead)
async def add_supply_item(
    cid: int,
    payload: schemas.SupplyItemCreate,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(make_contract_dep("supply:write")),
):
    contract = await db.get(models.SupplyContract, cid)
    if not contract:
        raise HTTPException(status_code=404, detail="供货合同不存在")
    mat = await db.get(models.Material, payload.material_id)
    if not mat:
        raise HTTPException(status_code=400, detail="物资不存在")
    # 单位口径（终局 A）：行单位必须 = 物料码库存单位（与采购同一判据）
    issue = unit_issue(payload.unit, mat.unit, side="供货", code=mat.code)
    if issue:
        raise HTTPException(status_code=400, detail=issue)
    # 重复明细校验：添加前拦截（供货以『各级分类 + 物资编码』组合唯一判定）
    await _check_supply_item_duplicate(db, cid, payload)
    # 累计列（delivered_qty / arrived_qty 等）为只读，Create 不可指定，新明细恒以 0 出生；
    # 数值一律由「下单→到货→移交→计价」单据流原子累加（见 shipment 流程）。
    # 因此这里不再需要 supply_chain_guard —— planned_qty ≥ 0 = 0 = 0 恒成立。
    item = models.SupplyItem(contract_id=cid, created_by=current_user.id, **payload.model_dump())
    db.add(item)
    # 🔴 审计 P5 A-1（2026-10-03）：`_check_supply_item_duplicate` 是**先查后插**，
    #   两个并发请求可以**同时**通过那个 SELECT（都读到「还没有」）⇒ 双双 INSERT。
    #   ⇒ 迁移 0071 已把判重键下沉为 DB 唯一约束 `uq_supply_items_dedup`
    #      （**NULLS NOT DISTINCT** —— cate1..6 可空，普通 UNIQUE 视 NULL 互不相等，
    #      那样「两条分类全 NULL 的同物资明细」会同时插进来 ⇒ 与应用层判重打架）。
    #   ⇒ 应用层判重保留（拦住绝大多数单请求重复、给出友好文案），
    #      DB 约束只在**并发窗口**兜底；撞上时把 IntegrityError 翻成 **409**（可重试），
    #      而不是让它冒到顶层变 500。
    try:
        await db.flush()
    except IntegrityError as e:
        await db.rollback()
        if _is_dedup_violation(e):
            raise HTTPException(
                409,
                "禁止添加重复明细：该合同已存在「相同物资 + 相同分类」的明细"
                "（并发提交所致，请刷新后查看）",
            ) from e
        raise
    # 分类主数据同步（2026-09-12 收口）：明细写入的分类必须**同时存在于本合同分类树**。
    # ⚠️ 收口前**只有 Excel 导入**会同步（本函数与 update 都不同步）⇒ 造成「物资明细有分类、
    #    『分类』页 0 个分类」的分叉（2026-09-01 树形化后一直如此；存量回填见迁移 0049）。
    #    此处复用导入侧的**同一个** find-or-create，保证「导入 / 人工新增 / 人工更新 / 回填」
    #    四条路径产出同一棵树。仅新增、从不删改；无分类时函数立即返回 0（近零成本）。
    await _sync_import_categories(db, cid, [{"cates": cate_values(item)}])
    await reconcile_rounding(db, "supply", cid, created_by=current_user.id)
    await db.commit()
    await db.refresh(item)
    ret = schemas.SupplyItemRead.model_validate(item)
    ret.line_amount = display_line_amount(item)
    # 新明细恒无下游（累计 0、无匹配）⇒ 状态只看合同是否已关闭。
    ret.edit_state = item_edit_state(
        side="supply", item=item, contract_status=contract.status
    )
    await fill_creator(db, [ret])  # 回填创建人（username），供前端展示
    return ret


# ------------------------- 明细更新 + 数量调整 -------------------------
@router.patch("/items/{item_id}", response_model=schemas.SupplyItemRead)
async def update_supply_item(
    item_id: int,
    payload: schemas.SupplyItemUpdate,
    db: AsyncSession = Depends(get_db),
    current: models.User = Depends(make_contract_item_dep("supply:write", item_model=models.SupplyItem)),
):
    item = await db.get(models.SupplyItem, item_id)
    if not item or item.deleted_at is not None:
        raise HTTPException(status_code=404, detail="明细不存在")
    # 🔴 2026-10-28 并发审计 B1：守卫读的是**累计量**（delivered/arrived/...），而那些列由
    #    下单/到货/移交路径在**行锁内**更新。此处若不加锁，就会「读旧累计 → 校验通过 →
    #    覆盖 planned_qty」，写出 planned_qty < delivered_qty 的坏数据（余量为负、看板失真）。
    #    ⚠️ 必须走 lock_contract_items（按 id 升序锁全合同），不能只锁本行 —— 后者与
    #    紧随其后的 reconcile_rounding 形成相反加锁顺序，会引入 40P01 死锁。
    await lock_contract_items(db, "supply", item.contract_id)
    await db.refresh(item)  # 锁内重读：拿到最新累计量与并发方刚写入的值
    # 乐观并发（B2）：refresh 后比 updated_at，避免把别人刚改的字段按旧快照覆盖。
    assert_fresh(item, payload.expected_updated_at, label="该明细")
    data = payload.model_dump(exclude_unset=True)
    data.pop("expected_updated_at", None)   # 不是列
    # P3 编辑边界（R-0231）：先判「这行还能改什么」，再动库。
    # edit_state 与读侧同一函数派生（合同 closed > 有进度/匹配 > 草稿），不留第二套阈值。
    state = await item_edit_state_for(db, side="supply", item=item)
    ensure_item_edit(side="supply", item=item, state=state, data=data)
    # 换物资 / 改分类（P3-1 + F6）：只有草稿态能走到这里（flowed/closed 已被上面拦下）⇒
    #   ① 换物资要先校验物资存在；② 两条键（物资 + 分类链）任一变化都要重跑**新增路径同一个**
    #      判重函数 —— 只判物资会漏掉「只改分类」造成的撞键（旧版会把它误报成 409 并发）。
    new_mid = data.get("material_id", item.material_id)
    material_changed = new_mid != item.material_id
    cates_changed = any(
        f in data and (data[f] or "") != (getattr(item, f, None) or "") for f in CATE_FIELDS
    )
    if material_changed or cates_changed:
        if material_changed and not await db.get(models.Material, new_mid):
            raise HTTPException(status_code=400, detail="物资不存在")
        new_cates = tuple(data.get(f, getattr(item, f)) for f in CATE_FIELDS)
        await _assert_supply_item_unique(db, item.contract_id, new_mid, new_cates)
    # 单位口径（终局 A）：供货与采购同一判据 —— 写后最终单位必须 = 物料码单位
    _mat = await db.get(models.Material, data.get("material_id", item.material_id))
    issue = unit_issue(data.get("unit", item.unit), _mat.unit if _mat else None,
                       side="供货", code=_mat.code if _mat else None)
    if issue:
        raise HTTPException(status_code=400, detail=issue)
    # 计划数量变更时自动记入调整日志
    if "planned_qty" in data and data["planned_qty"] != item.planned_qty:
        db.add(models.SupplyQtyAdjustment(
            item_id=item.id, old_qty=item.planned_qty, new_qty=data["planned_qty"],
            reason="明细编辑调整", adjusted_by=current.id,
        ))
    # 数字逻辑关系检查：计划量 ≥ 已下单 ≥ 已到货 ≥ 已移交，且 已计价 ≤ 计划量。
    # 累计列（delivered_qty / arrived_qty）只读、不在 schema 内，此处取明细当前值参与校验，
    # 确保 planned_qty 只能改到「不小于既有累计」的范围，防止改低计划量制造负余量。
    await supply_chain_guard(
        data.get("planned_qty", item.planned_qty),
        item.delivered_qty,
        item.arrived_qty,
        item.transferred_qty,
        item.priced_qty,
    )
    for k, v in data.items():
        setattr(item, k, v)
    try:
        await db.flush()
    except IntegrityError as e:
        # F6：撞判重键时**按约束名 + 本次改了什么**分流，文案与成因一一对应：
        #   · 本次换了物资 / 改了分类 ⇒ 400，说清是「该组合已存在」（用户自己能改）；
        #   · 本次没动这两个键却撞键 ⇒ 真并发窗口 ⇒ 409 可重试。
        #   ⚠️ 只用预检不够：预检与 UPDATE 之间有空隙，并发下照样会撞键 ⇒ 必须接异常。
        await db.rollback()
        name = _constraint_name(e)
        if name in ITEM_DEDUP_CONSTRAINT_NAMES and (material_changed or cates_changed):
            if material_changed:
                detail = (
                    "该「物资 + 分类」组合已存在：同一合同下不能有两条相同的明细"
                    "（本次更换物资与该组合冲突，请换物资或改分类）。"
                )
            else:
                detail = (
                    "该分类组合已被同物资的另一条明细占用：同一合同下不能有两条相同的明细"
                    "（本次修改分类与该组合冲突，请调整分类）。"
                )
            raise HTTPException(400, detail) from e
        if _is_dedup_violation(e):
            raise HTTPException(409, "并发提交所致，请刷新后查看") from e
        raise
    # 分类被改动时同步分类树（与新增端点同款收口）。
    # 只在**本次确实动了分类字段**时执行：本端点也被「合同税率批量改写」等场景使用
    # （不动分类），无条件同步纯属浪费一次查询。
    # 语义与导入/新增一致：仅新增节点；把分类**清空**不回删节点（既有红线：
    # 删除分类不影响已绑定到物资的分类文字）。
    if any(f in data for f in CATE_FIELDS):
        await _sync_import_categories(db, item.contract_id, [{"cates": cate_values(item)}])
    await reconcile_rounding(db, "supply", item.contract_id, created_by=current.id)
    await db.commit()
    await db.refresh(item)
    ret = schemas.SupplyItemRead.model_validate(item)
    ret.line_amount = display_line_amount(item)
    ret.edit_state = state  # 编辑边界：与本次写前判定同源（写成功后状态不会变：变了就不许写）
    await fill_creator(db, [ret])  # 回填创建人（username），供前端展示
    return ret


@router.delete("/items/{item_id}", dependencies=[Depends(make_contract_item_dep("supply:write", item_model=models.SupplyItem, block_if_closed=True))])
async def delete_supply_item(item_id: int, db: AsyncSession = Depends(get_db)):
    """软删供货明细（0097 / R-0232 P2：主语义=软删，不物理删）。

    软删前提（DEC-4：累加列全 0 + 无下游关联）与旧物理删守卫完全一致，仅把
    ``db.delete`` 换成 ``deleted_at=now()``：行保留（审计/追溯可查）、
    `uq_supply_items_dedup` 部分唯一让位 ⇒ 软删后可重加同物资同分类的明细。
    读路径统一过滤 ``deleted_at IS NULL``（详情/列表/导出/匹配/计价/物资历史）。
    DB 层兜底：触发器 ``trg_block_dirty_delete`` 拦截累加列非 0 的物理 DELETE。
    """
    item = await db.get(models.SupplyItem, item_id)
    if not item or item.deleted_at is not None:
        raise HTTPException(status_code=404, detail="明细不存在")
    # 进度核验（删除前置）：该明细「已下单/已到货/已移交/已计价数量/已收款金额」必须全为 0
    # （DEC-4：累加列全 0 才可软删）。任一不为 0 即说明已产生业务流转，软删会破坏
    # 下单→到货→移交→计价 的追溯链，故拦截。
    _blocked = []
    if abs(Decimal(str(item.delivered_qty or 0))) > _EPS:
        _blocked.append("已下单")
    if abs(Decimal(str(item.arrived_qty or 0))) > _EPS:
        _blocked.append("已到货")
    if abs(Decimal(str(item.transferred_qty or 0))) > _EPS:
        _blocked.append("已移交")
    if abs(Decimal(str(item.priced_qty or 0))) > _EPS:
        _blocked.append("已计价数量")
    # ⚠️ received_amount 为旧版漏判的第 5 个累加列（DEC-4 全 0 清单）：
    #   有收款分摊的明细物理删会让历史单据仍指旧 id、合计少算且无法回改。
    if abs(Decimal(str(item.received_amount or 0))) > _EPS:
        _blocked.append("已收款金额")
    if _blocked:
        raise HTTPException(
            status_code=400,
            detail=f"该明细存在业务进度（{('、'.join(_blocked))} 不为 0），不可删除。"
                   f"请先清理对应的下单/到货/移交/计价记录，或将相关数量调整归零后再删除。",
        )
    # 关联业务记录检查：仅拦截「真正代表跨对象业务流转」的记录（到货/移交/供需匹配）。
    # 数量调整日志(SupplyQtyAdjustment)是本明细自身的审计轨迹，外键为 ondelete=CASCADE，
    # 会随明细一并删除，不属于需保护的独立业务对象，故不拦截（否则任何调整过的明细都无法删）。
    # 与 delete_supply_contract 同口径，避免审计与追溯数据无声丢失。
    related = (
        (models.SupplyShipment, models.SupplyShipment.item_id),
    )
    for model, column in related:
        if await db.scalar(select(model).where(column == item_id)):
            raise HTTPException(
                status_code=400,
                detail="该明细已有关联的到货/移交/匹配记录，请先清理关联再删除",
            )
    # 移交记录挂在到货单上，通过本明细的 shipment 间接关联，需单独检查
    if await db.scalar(
        select(models.TransferRecord).where(
            models.TransferRecord.shipment_id.in_(
                select(models.SupplyShipment.id).where(models.SupplyShipment.item_id == item_id)
            )
        )
    ):
        raise HTTPException(
            status_code=400,
            detail="该明细已有关联的到货/移交/匹配记录，请先清理关联再删除",
        )
    # 软删（0097 / R-0232）：不物理删行。守卫已保证累加列全 0、无下游关联，
    # 打软删标后读路径（详情/列表/导出/匹配/计价/物资历史）统一消失，
    # `uq_supply_items_dedup` 部分唯一让位 ⇒ 可重加同物资同分类明细。
    item.deleted_at = func.now()
    await db.flush()
    # 软删行退出「合同总额 vs Σ明细展示」口径，尾差按剩余在用明细重算。
    await reconcile_rounding(db, "supply", item.contract_id)
    await db.commit()
    return {"ok": True, "deleted": item_id}


@router.post("/items/{item_id}/adjust", response_model=schemas.SupplyItemRead, summary="供货明细调整（数量/税率，带审计日志）")
async def adjust_supply_qty(
    item_id: int,
    payload: schemas.SupplyQtyAdjustmentCreate,
    db: AsyncSession = Depends(get_db),
    current: models.User = Depends(make_contract_item_dep("supply:write", item_model=models.SupplyItem, block_if_closed=True)),
):
    item = await db.get(models.SupplyItem, item_id)
    if not item or item.deleted_at is not None:
        raise HTTPException(status_code=404, detail="明细不存在")
    # 🔴 2026-10-28 并发审计 B1：见 update_supply_item 同名注释 —— 守卫必须在行锁内读累计量。
    await lock_contract_items(db, "supply", item.contract_id)
    await db.refresh(item)
    # 乐观并发（B2）：这是「绝对数量/税率」提交，最怕基于旧快照覆盖，必须校验版本。
    assert_fresh(item, payload.expected_updated_at, label="该明细")
    # 2026-10-17：本端点从「仅数量」扩展为「数量/税率」两维（前端「调整」弹窗两行提交）。
    # 只给**实际发生变化**的维度记审计行并改值：允许只改数量、只改税率、两者同改；
    # 均无变化时 400（避免弹窗原样保存也刷一条「10.00 → 10.00」的噪声审计）。
    qty_changed = payload.new_qty is not None and Decimal(str(payload.new_qty)) != item.planned_qty
    tax_changed = payload.new_tax_rate is not None and Decimal(str(payload.new_tax_rate)) != item.tax_rate
    if not qty_changed and not tax_changed:
        raise HTTPException(status_code=400, detail="数量与税率均无变化")
    # 数字逻辑关系检查：下调计划量时不得破坏已下单/已到货/已移交/已计价
    if qty_changed:
        await supply_chain_guard(
            payload.new_qty, item.delivered_qty, item.arrived_qty,
            item.transferred_qty, item.priced_qty,
        )
    db.add(models.SupplyQtyAdjustment(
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
    await reconcile_rounding(db, "supply", item.contract_id, created_by=current.id)
    await db.commit()
    await db.refresh(item)
    ret = schemas.SupplyItemRead.model_validate(item)
    ret.line_amount = display_line_amount(item)
    # 编辑边界：调整端点**不改**该状态（本端点是 flowed 明细改数量/税率的合法通道）。
    ret.edit_state = await item_edit_state_for(db, side="supply", item=item)
    await fill_creator(db, [ret])  # 回填创建人（username），供前端展示
    return ret


@router.get("/items/{item_id}/adjustments", response_model=List[schemas.SupplyQtyAdjustmentRead],
            dependencies=[Depends(make_contract_item_dep("supply:read", item_model=models.SupplyItem))])
async def list_adjustments(item_id: int,
                           response: Response,
                           limit: int = Query(200, ge=1, le=500, description="每页条数（S9：默认 200，最大 500，合同级明细放宽上限）"),
                           offset: int = Query(0, ge=0, description="偏移量"),
                           db: AsyncSession = Depends(get_db)):
    """某明细的调整流水（数量/税率，倒序），「调整人」返回账号名而非裸 user_id。

    ⚠️ 2026-10-17 起一行可含数量变更、税率变更或两者：``old_qty/new_qty`` 与
       ``old_tax_rate/new_tax_rate`` 均可空，读取侧按 ``is not None`` 判别该行
       含哪个维度，**勿把 NULL 当 0**。

    ⚠️ 异步会话下 relationship 默认 lazy="select"，直接访问会抛 MissingGreenlet，
       因此必须 selectinload 预加载 adjusted_by_user。

    S9 分页：默认 200 条/页，X-Total-Count 回传该明细全量数。
    """
    rows = await paginate(
        db,
        select(models.SupplyQtyAdjustment).where(models.SupplyQtyAdjustment.item_id == item_id)
        .options(selectinload(models.SupplyQtyAdjustment.adjusted_by_user))
        .order_by(models.SupplyQtyAdjustment.id.desc()),
        response=response, limit=limit, offset=offset,
    )
    return [
        with_adjuster_name(schemas.SupplyQtyAdjustmentRead, a)
        for a in rows
    ]


# ------------------------- 到货跟踪（发货） -------------------------
