"""采购 · 采购合同与明细（R-0336 4B：从 purchase.py 按域拆出）。"""
"""采购合同管理：合同/明细 CRUD、下单、到货跟踪、支付管理、数量调整、计价管理。
R-0341（2026-12-07）：本文件原有 852 行 / 12 个端点，按域拆为两个模块，本文件保留
合同头（列表 / 新建 / 候选 / 详情 / 编辑 / 税率 / 删除）与两个明细查重 helper
（`_assert_purchase_item_unique` / `_check_purchase_item_duplicate`，合同头创建也要用）：

- ``pur_contract_item``：明细新增 / 编辑 / 数量调整 / 调整记录 / 删除

⚠️ 聚合在 ``app/main.py``（父模块不 include 子模块，否则父子互引成环）。
"""
from decimal import Decimal

# R-0320：Decimal 与 float 直接比较会让 mypy 推断退化，也违反金额精度纪律（§⑱）
_EPS = Decimal("1e-9")
from typing import List, Optional
from fastapi import APIRouter, Depends, HTTPException, Response, Request, Query
from sqlalchemy import exists, or_, select, update as sa_update
from sqlalchemy.ext.asyncio import AsyncSession

from ..database import begin_snapshot_read, get_db
from ..deps import get_current_user
from .. import models, schemas, money
from ..constants import CONTRACT_CLOSED, CONTRACT_DRAFT
from ..contract_rules import ensure_contract_edit, ensure_contract_write, ensure_tax_rate_edit, contracts_downstream_map
from ..permissions import require_permission, require_any, has_permission, ADMIN_CODE
from ..contract_acl import (
    require_contract_permission,
    ContractType,
    get_user_contract_perms,
    contract_is_visible,
    effective_contract_codes,
    contract_has_code,
    contract_explicitly_denied,
)
from ..contract_acl_service import delete_contract_cascade_permissions
from ..print_guard import refuse_if_printed
from ..helpers import (
    assert_fresh,
    like_contains,
    paginate_rows,
)
from .. import warehouse_bom as bom
from ..money import r2, r4
from ..rounding import reconcile_rounding
from ..number_checks import purchase_order_guard, EPS, _r
from ..system_trees import stage_contract_tree_and_leaf, contract_leaf
from ..numbering_alloc import allocate_no, release_no  # 编号分配/回收（S15 下沉；release_no 见 R-0229）
from ..arrival_reverse import path_usage  # v6：跨层每套用量（与下单写值/反推同一函数）
# ⚠️ 刻意**不再**引入 _cate_key / _sync_import_categories：采购已取消四级分类，
#    导入去重口径收紧为「仅 material_id」，也不再同步分类主数据。
#    这两个函数在 supply.py 中原样保留，供货侧照常使用。


from .purchase import _CLOSED_CONTRACT_STATUSES, build_purchase_contract_read
# 降级开关的定义处是叶子模块（2026-12-06 分层修复），不再经 purchase 再导出
from ..feature_flags import cand_scope_enabled


router = APIRouter(prefix="/purchase-contracts", tags=["采购合同管理"])

@router.get("", response_model=List[schemas.PurchaseContractRead])
async def list_purchase_contracts(
    request: Request,
    response: Response,
    user: models.User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
    limit: int = Query(200, ge=1, le=1000, description="每页条数（S9 评审 A 方案：默认 200，不再支持缺省全量）"),
    offset: int = Query(0, ge=0, description="跳过条数"),
    q: str = Query("", description="搜索：合同编号 / 外部编号 / 供应商名称（不区分大小写，包含匹配）"),
):
    """列出采购合同：仅需登录，按 effective 合同级 read 过滤（F-001 修复）。

    - 不再要求全局 ``purchase:read``（否则 GRANT-only 用户看不到其被 GRANT 的合同，违反 A-AC5）。
    - 被 DENY 的合同不出现；仅有合同级 GRANT（无全局 read）也纳入；super-admin 直通全部。
    - 复用 ``contract_is_visible``（底层即 ``effective_contract_codes``），N+1 保留（#17 不动）。
    - 审计 P2 分页（对齐 supply.py 3ede5e6）：可选 ``?limit=&offset=``。S9 评审 A 方案：
      limit **默认 200**（旧契约「缺省返回全量」废除，防全表回包）；可见合同总数经
      ``X-Total-Count`` 响应头暴露。分页在内存过滤**之后**切片（合同级 ACL 的 effective
      集合无法下推 SQL，正确性优先于扫描量）。
    - ``q``（2026-10-27，与 supply 同口径）：合同号 / 外部编号 / 供应商名称的包含匹配，
      **在 SQL 侧先过滤** ⇒ `X-Total-Count` = 「搜索 + 可见」的条数。
    """
    perms_map = await get_user_contract_perms(request, user, db)
    is_super = has_permission(user, ADMIN_CODE)
    stmt = select(models.PurchaseContract).order_by(models.PurchaseContract.id.desc())
    kw = (q or "").strip()
    if kw:
        pat = like_contains(kw)
        stmt = stmt.join(
            models.Supplier, models.Supplier.id == models.PurchaseContract.supplier_id
        ).where(
            or_(
                models.PurchaseContract.contract_no.ilike(pat, escape="\\"),
                models.PurchaseContract.external_no.ilike(pat, escape="\\"),
                models.Supplier.name.ilike(pat, escape="\\"),
            )
        )
    contracts = (await db.execute(stmt)).scalars().all()

    def _visible(c):
        return contract_is_visible(user.permissions or [], perms_map, ContractType.PURCHASE, c.id, is_super_admin=is_super)

    # 「(可选 SQL 搜索) → 内存 ACL 过滤 → 切片」：capacity 按本次实际读到的行数，
    # X-Total-Count 按「可见（且命中搜索）」数 —— 前端按它翻页。
    page = paginate_rows(contracts, response=response, limit=limit, offset=offset,
                         capacity_name="purchase_contracts", predicate=_visible)
    # 编辑边界（P3/R-0231）：一次批量判定整页「有无下游」，再逐个构建（避免每合同 5 次 EXISTS）。
    down_map = await contracts_downstream_map(db, side="purchase", contract_ids=[c.id for c in page])
    reads = []
    for c in page:
        read = await build_purchase_contract_read(db, c, has_downstream=down_map.get(c.id, False))
        # 逐行写权限（2026-11-13）：与供货侧同口径 —— 全局码被本合同 DENY ⇒ False；
        # 仅本合同 GRANT（全局无码）⇒ True。前端据此显隐写入口。
        read.can_write = contract_has_code(
            user, perms_map, ContractType.PURCHASE, c.id, "purchase:write",
        )
        reads.append(read)
    return reads


@router.post("", response_model=schemas.PurchaseContractRead)
async def create_purchase_contract(
    payload: schemas.PurchaseContractCreate,
    db: AsyncSession = Depends(get_db),
    current: models.User = Depends(require_permission("purchase:write")),
):
    if not await db.get(models.Supplier, payload.supplier_id):
        raise HTTPException(status_code=400, detail="供应商不存在")
    # 合同编号由系统分配（必填、不可改）：payload 里已无 contract_no，故原「合同编号已存在」
    # 查重分支已成死代码并被删除——自动分配天然唯一，兜底靠 contract_no 的 unique 约束。
    # ⚠️ 并发不变量：allocate_no 抢到的行锁要持有到下方唯一的 commit()，
    #    这中间**严禁**插入任何额外的 commit()/rollback()，否则行锁提前释放、互斥失效。
    contract_no = await allocate_no(db, "PC")
    contract = models.PurchaseContract(
        contract_no=contract_no,
        # 空值归一：库中「空」只有 NULL 一种形态，避免 "" 与 NULL 并存
        external_no=(payload.external_no or "").strip() or None,
        supplier_id=payload.supplier_id,
        sign_date=payload.sign_date,
        status=payload.status,
        remark=payload.remark,
        created_by=current.id,
    )
    db.add(contract)
    await db.flush()
    # 🔴 审计 P5 A-1（2026-10-03 补）：与供货侧同款 —— **批量建合同**这条路径原先**完全
    #   没有判重**（而逐条加明细走 `_check_purchase_item_duplicate` ⇒ 两套口径矛盾）。
    #   业务已拍板「同一合同不允许两条相同物资的明细」⇒ 本路径补齐。
    #   ⚠️ 采购侧**无分类列**（已取消四级分类）⇒ 键只有 material_id，
    #      与 `_check_purchase_item_duplicate` 的口径**逐字一致**。
    #   ⚠️ 判重放在**插入前**；与 DB 唯一约束（`uq_purchase_items_dedup`）配套
    #      —— 应用层给友好文案，约束只兜**并发**窗口。
    seen_batch: set = set()
    for it in payload.items:
        if it.material_id in seen_batch:
            raise HTTPException(
                status_code=400,
                detail=f"同一采购合同内不允许出现两条相同物资的明细（物资 id={it.material_id}）",
            )
        seen_batch.add(it.material_id)
    for it in payload.items:
        if not await db.get(models.Material, it.material_id):
            raise HTTPException(status_code=400, detail=f"物资不存在: id={it.material_id}")
        db.add(models.PurchaseItem(contract_id=contract.id, created_by=current.id, **it.model_dump()))
    # 尾差对账（A-1 形态 2）：flush 让 Computed line_amount 生成后，末行补差 ±0.01 并写审计
    await db.flush()
    await reconcile_rounding(db, "purchase", contract.id, created_by=current.id)
    # D-19：合同树同步——同事务暂存「合同/采购合同/{contract_no}」叶，随本 commit 一并提交。
    # ⚠️ 必须在最终 commit 前且本函数内不提前 commit（allocate_no 行锁互斥约束）。
    await stage_contract_tree_and_leaf(db, "采购合同", contract_no)
    await db.commit()
    read = await build_purchase_contract_read(db, contract)
    read.can_write = True  # 本端点要求 purchase:write，创建者必然可写
    return read


# ⚠️ 路由注册顺序：本路由必须声明在 @router.get("/{cid}") **之前**，
#    否则 "/candidate-items" 会被路径参数 {cid} 捕获，导致 422（cid 无法解析为 int）。
@router.get("/candidate-items", response_model=List[schemas.PurchaseCandidateItem],
            summary="按物资筛选采购明细候选（供供货下单选择「对应采购合同」）")
async def list_candidate_items(
    material_id: int,
    response: Response,
    supply_contract_id: Optional[int] = None,
    mode: str = Query(
        "whole",
        description="whole=物资本身（旧行为）；component=该成品 BOM 的**全部后代件**"
                    "（支持跨层选孙件，每套用量按路径累乘求和）",
    ),
    limit: int = Query(200, ge=1, le=500, description="每页条数（S9：默认 200，最大 500，合同级明细放宽上限）"),
    offset: int = Query(0, ge=0, description="偏移量"),
    db: AsyncSession = Depends(get_db),
    # 权限用 require_any：下单场景的操作者可能只有 logistics:read（读取采购候选）而无
    # purchase:read，若只校验 purchase:read，下拉会 403 变空、用户无从选择。
    # ⚠️ logistics:read 是**只读**码（2026-11-13 由 logistics:write 改名）；发货/到货/移交
    #    的写闸仍是合同级 supply:write / purchase:write，不要把它接到任何写端点。
    user: models.User = Depends(require_any("purchase:read", "logistics:read")),
    # P1-4：合同级权限行（请求级缓存），供供货合同校验与采购结果过滤复用。
    perms_map: dict = Depends(get_user_contract_perms),
):
    """返回含指定 material_id 的采购明细候选列表，供供货下单弹窗的「对应采购合同」下拉使用。

    - 未下单量 remaining_qty = round(planned_qty - ordered_qty, 4)，
      与 number_checks.purchase_order_guard 逐字同口径；
    - 已下满（remaining_qty <= EPS）的明细不返回；
    - **已被供需匹配占用的明细不返回**（R-0258；与 `uq_sdm_purchase_item` 同口径，
      避免「下拉能选、保存才 400」）；
    - 已 completed / closed 的采购合同不返回（见 _CLOSED_CONTRACT_STATUSES）；
    - 按采购合同号升序、同合同内按明细 id 升序；
    - 不存在的 material_id 返回 []（不报错）；
    - **禁止客户端缓存**：下单会改变 ordered_qty，缓存必然导致余量显示陈旧。

    上下文收敛（遗留项 #4）：`supply_contract_id` 在开关开启（默认）时**必填**，
    且 material_id 必须真实出现在该供货合同的明细中，把可查询面从「全库物资」压缩到
    「当前供货合同的明细物资」，消除按 material_id 遍历枚举全库采购合同 / 供应商 /
    余量的信息泄露面。

    合同级可见性（P1-4）：只校验全局权限码不够——
      - 供货合同侧：只要提供了 `supply_contract_id`（含降级路径下仍传参），必须 effective
        含 `supply:read`，否则 403（与 `require_contract_permission("supply:read")` 同口径，
        只是本参数是 query 而非路径 `{cid}`，故手动校验）；
      - 采购合同侧：结果**逐条过滤**——被 DENY 的采购合同不下发候选。防「全局有
        purchase:read 但某合同被 DENY」的用户遍历 material_id 枚举任意采购合同的
        contract_no / supplier_name / planned_qty / ordered_qty / remaining_qty。
      - ⚠️ **logistics:read 旁路**（2026-11-13）：下单操作者通常没有 `purchase:read`
        （否则不必单独授该码），若照搬"必须可见"的判定，他自己的候选会被**全部滤掉**
        —— 实测表现为 200 + 空列表，前端显示"无可选采购明细"，等于功能仍不可用。
        故该码持有者只在「该采购合同**没有显式 DENY** purchase:read」时放行；
        DENY 优先级高于任何全局码（与本项目 ACL 一贯语义一致）。

    ⚠️ 参数签名声明为 Optional 而非必填 int，是为了让降级开关 `SSR_CAND_SCOPE=0` 能真正
       「不改代码即回退旧行为」——若声明为必填，关掉开关后不带该参数仍会被 FastAPI 拦成 422，
       逃生门形同虚设。开关开启时由下方代码显式强制必填（400），实际约束强度不打折。

    返回契约（schemas.PurchaseCandidateItem 字段集）**完全不变**，前端渲染逻辑无需改动。
    """
    response.headers["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response.headers["Pragma"] = "no-cache"

    # ---------- 上下文校验（可经 SSR_CAND_SCOPE=0 降级关闭） ----------
    if cand_scope_enabled():
        if supply_contract_id is None:
            raise HTTPException(status_code=400, detail="缺少参数 supply_contract_id（下单上下文）")
        if not await db.get(models.SupplyContract, supply_contract_id):
            raise HTTPException(status_code=404, detail="供货合同不存在")
        in_contract = await db.scalar(
            select(
                exists().where(
                    models.SupplyItem.contract_id == supply_contract_id,
                    models.SupplyItem.material_id == material_id,
                    # 0097（R-0232 复查）：软删行不能作为「该物资属于本供货合同」的依据——
                    # 与下方候选结果集的 deleted_at 过滤同口径，否则上下文闸门与实际候选分叉。
                    models.SupplyItem.deleted_at.is_(None),
                )
            )
        )
        if not in_contract:
            raise HTTPException(status_code=400, detail="该物资不属于当前供货合同")

    # ---------- 合同级可见性（P1-4） ----------
    # 供货合同侧：下单操作者必须能读该供货合同（effective 含 supply:read）。
    # 独立于 SSR_CAND_SCOPE 开关：只要提供了 supply_contract_id 就校验（降级路径下
    # 不带该参数时无合同上下文可校验，但下方采购合同结果过滤始终生效）。
    is_super = has_permission(user, ADMIN_CODE)
    if supply_contract_id is not None and not contract_is_visible(
        user.permissions or [], perms_map, ContractType.SUPPLY, supply_contract_id,
        is_super_admin=is_super,
    ):
        raise HTTPException(
            status_code=403,
            detail=f"无权限读取该供货合同（缺少 supply:read，合同范围 supply:{supply_contract_id}）",
        )

    if mode not in ("whole", "component"):
        raise HTTPException(status_code=400, detail="mode 只支持 whole / component")
    # v6/C3：component 模式按「成品的**全部后代件**」过滤（跨层混买是真实需求）。
    # 每套用量统一走 `arrival_reverse.path_usage` —— 与下单写
    # `PurchaseOrder.component_qty_per`、到货反推消费完全同函数，避免三处口径漂移。
    # ⚠️ 不能只取 `active_edges[root]`（直接子件）：那会让三级 BOM 的孙件在下拉里消失，
    #    前端无法选到它，跨层采购只能绕过 UI 调 API（D4 回放即如此）。
    child_ratio: dict[int, Decimal] = {}
    if mode == "component":
        edges = await bom.active_edges(db)
        root = int(material_id)
        reachable: set[int] = set()
        stack = [root]
        while stack:
            cur = stack.pop()
            for cid, _qp in (edges.get(cur) or []):
                cid = int(cid)
                if cid == root or cid in reachable:
                    continue
                reachable.add(cid)
                stack.append(cid)
        try:
            child_ratio = {
                mid: path_usage(edges, root, mid) for mid in sorted(reachable)
            }
        except ValueError as exc:
            # 成环 / 超深属数据异常：读端点也不该 500，明确告诉用户先修 BOM。
            raise HTTPException(status_code=400, detail=f"该成品的套装组成无法展开：{exc}") from exc
        child_ratio = {mid: qp for mid, qp in child_ratio.items() if qp > 0}
        if not child_ratio:
            return paginate_rows([], response=response, limit=limit, offset=offset)

    rows = (await db.execute(
        select(models.PurchaseItem, models.PurchaseContract, models.Supplier)
        .join(models.PurchaseContract, models.PurchaseContract.id == models.PurchaseItem.contract_id)
        .outerjoin(models.Supplier, models.Supplier.id == models.PurchaseContract.supplier_id)
        .where(
            models.PurchaseItem.material_id.in_(list(child_ratio.keys()))
            if mode == "component"
            else models.PurchaseItem.material_id == material_id
        )
        # 0097：软删明细不作为联动/下单候选（行仍参与历史追溯，但不再产生新业务）。
        .where(models.PurchaseItem.deleted_at.is_(None))
        # R-0258 / P2d-2：**已占用的采购明细不再作为候选** —— 唯一判据是新外键
        # （存在未作废、且已挂供货单的联动下单）。匹配表已删，不再有手工匹配占位。
        .where(
            ~exists().where(
                models.PurchaseOrder.item_id == models.PurchaseItem.id,
                models.PurchaseOrder.supply_shipment_id.is_not(None),
                models.PurchaseOrder.voided_at.is_(None),
            )
        )
        # 已完结 / 已关闭的采购合同不应再被联动下单（独立于权限的正确性修复，
        # 不受 SSR_CAND_SCOPE 控制——它修的是业务缺陷，不是隔离策略）。
        .where(models.PurchaseContract.status.notin_(_CLOSED_CONTRACT_STATUSES))
        .order_by(models.PurchaseContract.contract_no.asc(), models.PurchaseItem.id.asc())
    )).all()
    mat = await db.get(models.Material, material_id)
    _mat_map = {}
    if mode == "component" and child_ratio:
        _ids = list(child_ratio.keys())
        _mat_map = {
            int(mid): m
            for mid, m in (await db.execute(
                select(models.Material.id, models.Material).where(models.Material.id.in_(_ids))
            )).all()
        }
    out: List[schemas.PurchaseCandidateItem] = []
    # 下单操作者的旁路：有 logistics:read 时，采购合同"不可见"不再直接丢弃，
    # 只有**显式 DENY** 才拦（见 docstring「logistics:read 旁路」）。
    _logi_reader = has_permission(user, "logistics:read")
    for p_item, contract, supplier in rows:
        remaining = round(_r(p_item.planned_qty) - _r(p_item.ordered_qty), 4)
        if remaining <= EPS:
            continue  # 已下满的采购明细不应出现在下拉里
        # P1-4：采购合同级可见性过滤——被 DENY 的采购合同不进入候选。
        if not contract_is_visible(
            user.permissions or [], perms_map, ContractType.PURCHASE, contract.id,
            is_super_admin=is_super,
        ):
            _bypass = _logi_reader and not contract_explicitly_denied(
                perms_map, ContractType.PURCHASE, contract.id, "purchase:read",
            )
            if not _bypass:
                continue
        _child_mat = _mat_map.get(int(p_item.material_id)) if mode == "component" else None
        # 金额链：unit → 含税（r2）→ 折算到套（r2）；component 用已 r2 的含税单价再乘配比
        _u = money._d(p_item.unit_price)
        _t = money._d(p_item.tax_rate)
        _uwt = money.r2(_u * (Decimal(1) + _t))
        _cps = (money.r2(money._d(_uwt) * child_ratio[int(p_item.material_id)])
                if mode == "component" else _uwt)
        out.append(schemas.PurchaseCandidateItem(
            purchase_item_id=p_item.id,
            contract_id=contract.id,
            contract_no=contract.contract_no,
            supplier_name=supplier.name if supplier else None,
            material_id=p_item.material_id,
            material_code=(_child_mat.code if _child_mat else (mat.code if mat else None)),
            name=p_item.name,
            spec=p_item.spec,
            unit=p_item.unit or "件",
            planned_qty=_r(p_item.planned_qty),
            ordered_qty=_r(p_item.ordered_qty),
            remaining_qty=remaining,
            component_material_id=(p_item.material_id if mode == "component" else None),
            qty_per=(float(child_ratio[int(p_item.material_id)])
                     if mode == "component" else None),
            procurement_mode=mode,
            unit_price=money.r2(money._d(p_item.unit_price)),
            tax_rate=money.r4(money._d(p_item.tax_rate)),  # NUMERIC(6,4)，不能 r2（0.0325→0.03 会与含税价矛盾）
            unit_price_with_tax=_uwt,
            converted_per_set=_cps,
        ))
    # S9 分页：ACL 过滤（已下满剔除 + DENY 剔除）在 Python 层完成 → 此处只做计数 + 切片；
    # X-Total-Count 返回过滤后总数（前端下拉消费，量级有限）。
    return paginate_rows(out, response=response, limit=limit, offset=offset)


@router.get("/{cid}", response_model=schemas.PurchaseContractRead)
async def get_purchase_contract(
    cid: int,
    db: AsyncSession = Depends(get_db),
    user: models.User = Depends(require_contract_permission("purchase:read", ContractType.PURCHASE)),
    perms_map: dict = Depends(get_user_contract_perms),
):
    # 单快照读（2026-10-28 审计 B6）：与供货详情同构 —— 多语句拼装，必须共享一个快照。
    await begin_snapshot_read(db)
    c = await db.get(models.PurchaseContract, cid)
    if not c:
        raise HTTPException(status_code=404, detail="采购合同不存在")
    read = await build_purchase_contract_read(db, c)
    # 详情页写入口显隐依据（同列表口径）
    read.can_write = contract_has_code(
        user, perms_map, ContractType.PURCHASE, cid, "purchase:write",
    )
    return read


@router.patch("/{cid}", response_model=schemas.PurchaseContractRead)
async def update_purchase_contract(
    cid: int,
    payload: schemas.PurchaseContractUpdate,
    db: AsyncSession = Depends(get_db),
    _=Depends(require_contract_permission("purchase:write", ContractType.PURCHASE)),
):
    # 行锁（2026-10-28 并发审计 B2）：同供货侧 update_supply_contract —— 状态机校验须在锁内。
    c = (
        await db.execute(
            select(models.PurchaseContract)
            .where(models.PurchaseContract.id == cid)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if not c:
        raise HTTPException(status_code=404, detail="采购合同不存在")
    # 乐观并发（2026-10-28 审计 B2）：锁只保证串行，不保证「你看到的是最新版」。
    assert_fresh(c, payload.expected_updated_at, label="该采购合同")
    data = payload.model_dump(exclude_unset=True)
    data.pop("expected_updated_at", None)   # 不是列，别让它走到 setattr
    # 审计 P2-#6（保守 A）：采购合同无 effective/expiry 列，故只过状态守卫；
    # 传合并后的最终状态（只看入参放不住「未改状态却仍被拦」这类误伤）。
    ensure_contract_write(
        owner_label="采购",
        current_status=c.status,
        final_status=data.get("status", c.status),
    )
    # P3 编辑边界（R-0231）：与供货侧同口径（只对真正变化的字段生效）。
    await ensure_contract_edit(db, side="purchase", contract=c, data=data)
    for k, v in data.items():
        setattr(c, k, v)
    await db.commit()
    read = await build_purchase_contract_read(db, c)
    read.can_write = True  # 本端点要求 purchase:write（合同级）
    return read


@router.patch("/{cid}/tax-rate", response_model=schemas.PurchaseContractRead,
              summary="合同税率批量同步到全部明细（单事务）")
async def set_purchase_tax_rate(
    cid: int,
    payload: schemas.ContractTaxRateIn,
    db: AsyncSession = Depends(get_db),
    _=Depends(require_contract_permission("purchase:write", ContractType.PURCHASE)),
):
    """把合同税率一次性写入全部明细（2026-10-28 并发审计 B4，与供货侧同构）。

    为什么需要独立端点：前端原先循环 N 次 ``PATCH /items/{id}``，每条都触发
    ``reconcile_rounding`` 对**全合同** ``FOR UPDATE`` ⇒ O(N²) 行锁；且中途失败
    （网络中断 / 某条 500）会留下「合同头已改、明细只改了一半」的**半套税率**。

    本端点 = 一条 ``UPDATE ... WHERE contract_id``（DB 内一次性完成）+ 一次尾差对账 +
    一次 commit ⇒ 全有或全无，且锁只有一轮。
    """
    c = (
        await db.execute(
            select(models.PurchaseContract)
            .where(models.PurchaseContract.id == cid)
            .with_for_update()
        )
    ).scalar_one_or_none()
    if not c:
        raise HTTPException(status_code=404, detail="采购合同不存在")
    # 乐观并发（B2）：批量改税率覆盖全部明细，旧快照提交的代价最大。
    assert_fresh(c, payload.expected_updated_at, label="该采购合同")
    # P3 编辑边界（R-0231）：与供货侧同构 —— 批量端点也必须过同一处判据。
    await ensure_tax_rate_edit(db, side="purchase", contract=c, new_tax_rate=payload.tax_rate)
    c.tax_rate = Decimal(str(payload.tax_rate))
    await db.execute(
        sa_update(models.PurchaseItem)
        .where(models.PurchaseItem.contract_id == cid)
        .values(tax_rate=payload.tax_rate)
    )
    await reconcile_rounding(db, "purchase", cid)
    await db.commit()
    read = await build_purchase_contract_read(db, c)
    read.can_write = True  # 本端点要求 purchase:write（合同级）
    return read


@router.delete("/{cid}")
async def delete_purchase_contract(
    cid: int,
    db: AsyncSession = Depends(get_db),
    current: models.User = Depends(require_contract_permission("purchase:write", ContractType.PURCHASE)),
):
    c = await db.get(models.PurchaseContract, cid)
    if not c:
        raise HTTPException(status_code=404, detail="采购合同不存在")
    # 守卫 0（P0/R-0228）：本合同下任何单据打印过，就不许删合同（同供货侧口径）。
    await refuse_if_printed(
        db, label=f"采购合同 {c.contract_no}", contract_type="purchase", contract_id=cid
    )
    # 状态守卫：仅 draft / closed 可删除（活跃合同不允许误删）
    if c.status not in (CONTRACT_DRAFT, CONTRACT_CLOSED):
        raise HTTPException(status_code=400, detail="仅 draft/closed 状态的合同可删除")
    items = (
        await db.execute(select(models.PurchaseItem).where(models.PurchaseItem.contract_id == cid))
    ).scalars().all()
    item_ids = [i.id for i in items]
    # 关联业务记录检查：避免误删导致审计/追溯数据丢失
    if await db.scalar(select(models.PurchaseArrival).where(models.PurchaseArrival.contract_id == cid)):
        raise HTTPException(status_code=400, detail="该合同已存在到货记录，无法删除（请先清理相关到货记录）")
    if await db.scalar(select(models.PurchaseSignoff).where(models.PurchaseSignoff.contract_id == cid)):
        raise HTTPException(status_code=400, detail="该合同已存在签收记录，无法删除（请先清理相关签收记录）")
    if await db.scalar(select(models.PurchaseOrder).where(models.PurchaseOrder.contract_id == cid)):
        raise HTTPException(status_code=400, detail="该合同已存在下单记录，无法删除（请先清理相关下单记录）")
    if await db.scalar(select(models.PurchasePayment).where(models.PurchasePayment.contract_id == cid)):
        raise HTTPException(status_code=400, detail="该合同已存在付款记录，无法删除（请先清理相关付款记录）")
    if item_ids:
        if await db.scalar(select(models.PurchaseQtyAdjustment).where(models.PurchaseQtyAdjustment.item_id.in_(item_ids))):
            raise HTTPException(status_code=400, detail="该合同明细存在数量调整记录，无法删除（请先清理相关记录）")
    if await db.scalar(select(models.PurchasePricingApply).where(models.PurchasePricingApply.contract_id == cid)):
        raise HTTPException(status_code=400, detail="该合同已存在计价申请记录，无法删除（请先清理相关记录）")
    # D-19：合同树同步——删除前检查「合同/采购合同/{contract_no}」叶是否被资料库附件挂载。
    # 有挂载 → 拒绝删合同（附件标签 FK RESTRICT 语义，用户拍板）；无挂载 → 同事务暂存删叶。
    leaf = await contract_leaf(db, "采购合同", c.contract_no)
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
    await delete_contract_cascade_permissions(db, ContractType.PURCHASE, cid, current.id)
    await db.commit()
    return {"ok": True, "deleted": cid}


async def _assert_purchase_item_unique(db: AsyncSession, cid: int, material_id: int) -> None:
    """判重**核心**：同合同内物资编码已存在即重复（采购无分类列）。

    新增与换物资（``update_purchase_item``）共用，口径与 ``uq_purchase_items_dedup`` 逐字一致。
    """
    mat = await db.get(models.Material, material_id)
    # ⚠️ 0097（R-0232）：判重只对**在用**明细生效（软删行不参与），与 DB 侧部分唯一
    #    `uq_purchase_items_dedup WHERE deleted_at IS NULL` 口径一致。
    existing = await db.scalars(
        select(models.PurchaseItem).where(
            models.PurchaseItem.contract_id == cid,
            models.PurchaseItem.deleted_at.is_(None),
        )
    )
    for it in existing:
        if it.material_id == material_id:
            raise HTTPException(
                status_code=400,
                detail=f"禁止添加重复明细：该采购合同已存在物资编码「{mat.code if mat else material_id}」的明细，不可重复添加。",
            )


async def _check_purchase_item_duplicate(
    db: AsyncSession, cid: int, payload: schemas.PurchaseItemCreate
) -> None:
    """添加采购明细前的重复校验（添加操作执行前拦截）。

    判定口径：同一合同内，物资编码（经 material_id 唯一对应）已存在即视为重复项。
    采购明细刻意不含四级分类，故仅以物资编码唯一判定。

    实现已下沉到 ``_assert_purchase_item_unique``（P3 换物资复用同一口径），本函数保留为
    「新增路径」的语义入口。
    """
    await _assert_purchase_item_unique(db, cid, payload.material_id)
