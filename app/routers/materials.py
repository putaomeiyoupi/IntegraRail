"""物资主数据接口 —— 核心档案 CRUD / 读侧 / 生命周期动作。

R-0291 P0（2026-12-02）从 parties.py 拆出；R-0338（2026-12-07）按域再拆：

- 本文件：列表 / 选项 / 历史 / 新建 / 编辑 / 删除 / 启用 / 刷新参考价 / 复制为新编码，
  以及跨域共享 helper（查重口径 `_norm_key` / `_find_dup_material`、BOM 留痕 `_bom_change`）。
- ``mat_bom``：套装组成（BOM）的读 + 增 / 改 / 删。
- ``mat_import``：物资 Excel 导入。

⚠️ 聚合在 ``app/main.py``（父模块不 include 子模块，否则父子互引成环）。

职责边界
--------
本模块只管**物资主数据**：物料档案、套件组成（BOM）、导入导出、附件。
不含：客户 / 供应商 / 地址簿（仍在 parties.py）。
仓库与合同通过本模块的只读端点取候选，读取判据沿用调用方权限。
"""
import re
from decimal import Decimal
from typing import List, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import select, or_, func, text
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models, schemas
from .. import ref_price
from ..asset_code import normalize_material_code, is_valid_material_code
from ..contract_acl import ContractType, get_user_contract_perms, effective_contract_codes
from ..database import get_db
from ..deps import get_current_user
from ..helpers import (
    paginate, paginate_rows, like_contains,
    code_natural_order as _code_natural_order,
)
from ..ingest import notes as ingest_notes
from ..numbering_alloc import allocate_no
from ..permissions import require_permission, require_any, has_permission, ADMIN_CODE
from ..storage import url_of
from ..system_trees import (
    stage_material_category_leaf,
    stage_drop_category_leaf_if_free,
    category_still_in_use,
)

router = APIRouter(tags=["物资主数据"])

# 存储：物资附件/导入结果一律经 app.storage 抽象读写（切换对象存储后无需改本文件）
ALLOWED_PHOTO_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp"}
ALLOWED_DOC_EXT = {".pdf"}

# ------------------------- 物资目录 -------------------------
async def _material_has_assets(db: AsyncSession, mid: int, *, unclosed_only: bool = False) -> bool:
    """该物料是否已生成实物资产（P2 建表前恒为 False）。

    ⚠️ 用 `to_regclass` 探测表是否存在，而不是 try/except 吞异常：后者会把
    「连接断了」「权限不足」一并当成「没有资产」，让护栏静默失效。
    """
    exists = await db.scalar(text("SELECT to_regclass('inventory_assets') IS NOT NULL"))
    if not exists:
        return False
    sql = "SELECT 1 FROM inventory_assets WHERE material_id = :m"
    if unclosed_only:
        sql += " AND status <> 'scrapped'"
    sql += " LIMIT 1"
    return bool(await db.scalar(text(sql), {"m": mid}))


async def _material_has_stock(db: AsyncSession, mid: int) -> bool:
    """是否存在非零库存（任意仓；可用或待检任一非零）。用于禁止「有库存的物料切成 serial」。"""
    return bool(await db.scalar(text(
        "SELECT 1 FROM stock_balances WHERE material_id = :m "
        "AND (qty <> 0 OR pending_qty <> 0) LIMIT 1"
    ), {"m": mid}))


async def _material_has_contract_refs(db: AsyncSession, mid: int) -> bool:
    """是否被未软删的合同明细引用（供货或采购任一侧）。

    用于禁止改「库存单位」：`materials.unit` 是仓储 / BOM / 库存流水 / 资产建码的唯一记账单位，
    一旦已经被合同行引用，改单位等于把**在途与历史**悄悄换算成另一套量纲，
    而单据上的 `unit` 文字还是旧的 —— 事后无法从数据看出差异（2026-12-13，R-0305 收尾）。
    """
    if await db.scalar(select(models.SupplyItem.id).where(
        models.SupplyItem.material_id == mid,
        models.SupplyItem.deleted_at.is_(None),
    ).limit(1)):
        return True
    if await db.scalar(select(models.PurchaseItem.id).where(
        models.PurchaseItem.material_id == mid,
        models.PurchaseItem.deleted_at.is_(None),
    ).limit(1)):
        return True
    return False


async def _fill_attachments(db: AsyncSession, mats: list) -> list:
    """批量加载 attachments 并填充进 MaterialRead（避免列表接口 N+1）。"""
    if not mats:
        return []
    ids = [m.id for m in mats]
    rows = (await db.execute(
        select(models.Attachment).where(
            models.Attachment.owner_type == "material",
            models.Attachment.owner_id.in_(ids),
        )
    )).scalars().all()
    by_mid: dict = {}
    for a in rows:
        by_mid.setdefault(a.owner_id, []).append(a)
    out = []
    for m in mats:
        rd = schemas.MaterialRead.model_validate(m)
        rd.attachments = [
            schemas.AttachmentRead(
                id=a.id,
                owner_type=a.owner_type,
                owner_id=a.owner_id,
                category=a.category,
                storage_key=a.storage_key,
                original_name=a.original_name,
                mime_type=a.mime_type,
                size=a.size,
                url=url_of(a.storage_key),
                created_at=a.created_at,
                # 清洗状态镜像：与 `attachments._to_read` **保持同口径**（同一个
                # `AttachmentRead` 有两处构造点，⚠️ 字段集不一致会让同一模型在不同端点
                # 表达不同事实）。2026-09-21 D3 补齐 —— 降级角标需要它，而且
                # `degraded` 若留 schema 默认 `False` 会**谎报**（明明降级却说没有），
                # 比"缺这个字段"更糟 ⇒ 要么不给，要么给对。
                clean_status=a.clean_status,
                clean_error=a.clean_error,
                clean_note=a.clean_note,
                degraded=ingest_notes.is_degraded(a),
            )
            for a in by_mid.get(m.id, [])
        ]
        out.append(rd)
    return out


@router.get("/materials", response_model=List[schemas.MaterialRead], dependencies=[Depends(require_permission("material:read"))])
async def list_materials(
    response: Response,
    q: Optional[str] = None,
    limit: int = Query(200, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    active: Optional[bool] = Query(None, description="None=全部（列表页）；true=仅在用（下拉候选）"),
    db: AsyncSession = Depends(get_db),
):
    """物资列表；`q` 可选：按 名称/规格/品牌 模糊匹配（pg_trgm 索引加速 %kw% ilike）。

    S9 分页：默认 200 条/页，X-Total-Count 回传**过滤后**全量数。"""
    stmt = select(models.Material)
    if q and q.strip():
        kw = like_contains(q.strip())
        stmt = stmt.where(or_(
            models.Material.name.ilike(kw, escape="\\"),
            models.Material.spec.ilike(kw, escape="\\"),
            models.Material.brand.ilike(kw, escape="\\"),
        ))
    if active is not None:  # 0097：停用过滤
        stmt = stmt.where(models.Material.is_active == active)
    # 按编码「自然序（数值序）」返回：物资编码 M{SEQ:3} 越过 999 变 M1000，纯字典序会把
    # M1000 排到 M999 前；_code_natural_order 提取数字段转整数排序。前端 materials.js 不二次
    # 排序，接口顺序即物资列表页展示顺序（含 q 模糊搜索结果，同样自然序）。
    stmt = stmt.order_by(*_code_natural_order(models.Material.code))
    rows = await paginate(db, stmt, response=response, limit=limit,
                          offset=offset, capacity_name="materials")
    out = await _fill_attachments(db, rows)
    # R-0291：列表要区分「成品 / 叶子」——前端「成品交付」列只对成品显示「整件/可拆」。
    #   一次 GROUP BY 聚合，不逐条查 BOM（N+1）。
    if out:
        ids = [int(m.id) for m in out]
        cnt_rows = (await db.execute(
            select(models.MaterialBom.product_material_id, func.count())
            .where(models.MaterialBom.product_material_id.in_(ids),
                   models.MaterialBom.is_active.is_(True))
            .group_by(models.MaterialBom.product_material_id)
        )).all()
        cnt = {int(pid): int(n) for pid, n in cnt_rows}
        for m in out:
            m.has_bom = cnt.get(int(m.id), 0) > 0
    return out


@router.get("/materials/options", response_model=List[schemas.MaterialOptionOut],
            dependencies=[Depends(require_any(
                "material:read", "supply:read", "purchase:read", "warehouse:read",
                "commissioning:read",
            ))])
async def list_material_options(
    response: Response,
    q: Optional[str] = None,
    include_inactive: bool = Query(False),
    limit: int = Query(500, ge=1, le=1000),
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db),
):
    """物资下拉候选的**瘦接口**（P1 / B3a；v1.3 WP1 扩到仓库/调试跨模块候选）。

    与 `GET /materials` 的唯一区别就是「不带什么」：返回**最小 11 个字段**
    （id/code/name/spec/unit/version_tag/is_whole_unit/has_bom/bom_item_count/
    tracking_mode/is_active），**不含** `attachments` / `photo_url` / `doc_url` / `category`
    —— 合同明细/仓库/调试下拉只需要「能选、能区分版本、能显示 BOM 徽标、能分串号/数量」，
    附件是 payload 的大头（每条约 250–300 B）。

    权限 = 调用方只读码之一（material / supply / purchase / warehouse / commissioning）。
    本接口只返回最小候选字段，不替代 `GET /materials`（后者仍只认 `material:read`）。

    `has_bom` / `bom_item_count` 由**一次 GROUP BY 聚合**随列表带回，杜绝逐条查 BOM（N+1）。
    默认只返回 `is_active = true`（下拉候选口径）；传 `include_inactive=true` 才含停用行
    （仓库退货/实物码筛选、调试模板「存量已绑但停用」场景；行内 `is_active=false` 灰标）。

    ⚠️ 本路由必须定义在**任何 `/materials/{...}` 路径参数路由之前**：FastAPI 按注册顺序
    匹配，否则 `options` 会被当成 `{mid}` 解析成 422。
    """
    # 一次聚合：启用中的 BOM 行按父件计数（停用行不参与配套计算，与 ix_mb_product 同口径）
    bom_agg = (
        select(
            models.MaterialBom.product_material_id.label("pid"),
            func.count().label("cnt"),
        )
        .where(models.MaterialBom.is_active.is_(True))
        .group_by(models.MaterialBom.product_material_id)
        .subquery()
    )
    stmt = (
        select(models.Material, func.coalesce(bom_agg.c.cnt, 0))
        .outerjoin(bom_agg, bom_agg.c.pid == models.Material.id)
    )
    if not include_inactive:
        stmt = stmt.where(models.Material.is_active.is_(True))
    if q and q.strip():
        kw = like_contains(q.strip())
        stmt = stmt.where(or_(
            models.Material.name.ilike(kw, escape="\\"),
            models.Material.code.ilike(kw, escape="\\"),
            models.Material.spec.ilike(kw, escape="\\"),
        ))
    stmt = stmt.order_by(*_code_natural_order(models.Material.code))
    rows = (await db.execute(stmt)).all()
    # 分页与 X-Total-Count 统一走 helpers（门禁 R3）：内存版 paginate_rows 的语义与
    # 列表端点一致 —— X-Total-Count = **过滤后**全量，切片由它负责。
    page = paginate_rows(rows, response=response, limit=limit, offset=offset,
                         capacity_name="materials")
    return [
        schemas.MaterialOptionOut(
            id=int(m.id), code=m.code, name=m.name, spec=m.spec, unit=m.unit,
            version_tag=m.version_tag, is_whole_unit=bool(m.is_whole_unit),
            has_bom=int(cnt) > 0, bom_item_count=int(cnt),
            tracking_mode=m.tracking_mode or "quantity",
            is_active=bool(m.is_active),
        )
        for m, cnt in page
    ]


@router.get("/materials/{mid}/history", dependencies=[Depends(require_permission("material:read"))])
async def material_history(
    mid: int,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """物资过往供货/采购历史统计：按 material_id 汇总其在各供货/采购合同明细中的记录。

    返回供货侧、采购侧各一份清单，每行含：合同号、合同方（客户/供应商）、数量、单价（不含税）。
    用于「物资库」行内「过往统计」视图。单价取明细的 unit_price，为不含税单价（与系统其它明细表一致）。

    🔴 合同级 ACL（P1-4，2026-10-03 修复）：本端点原先只挂 `party:read`（现已改为 `material:read`），
    却**同时返回供货侧与采购侧**的合同号、对方单位名、计划量、单价、状态，
    且**全程不查任何合同级 ACL** ⇒ 持 `party:read` 但无 `purchase:read` 的账号
    （演示预设 `sales` 正是此组合）可读到**采购合同**号、供应商名、数量、单价（反之亦然）；
    合同级 `DENY` 授权同样被完全绕过（压根不查 `perms_map`）。

    ⇒ 现按 `ContractType.SUPPLY` / `PURCHASE` **逐行过滤**：与 `categories.py` 的
    `_ensure_contract_scope` 同款判据（`effective_contract_codes` + super-admin 直通），
    只是本端点是**列表**而非单条，故用「逐行剔除」而非「整单 403」——
    保留「有权限的那部分合同可见」这一原有语义，不把端点变成全有或全无。
    """
    m = await db.get(models.Material, mid)
    if not m:
        raise HTTPException(status_code=404, detail="物资不存在")

    perms_map = await get_user_contract_perms(request, current_user, db)
    is_super = has_permission(current_user, ADMIN_CODE)

    def _visible(ct: ContractType, cid: int) -> bool:
        """该合同是否对当前用户可见（合同级 ACL；super-admin 直通）。"""
        need = "supply:read" if ct == ContractType.SUPPLY else "purchase:read"
        return need in effective_contract_codes(
            current_user.permissions or [], perms_map, ct, cid, is_super_admin=is_super
        )

    # ---------- 供货侧：SupplyItem(material_id) → SupplyContract → Customer ----------
    # ⚠️ 0097：软删明细不出现在物资历史（「已删行不出现在列表/导出」收口）。
    s_rows = (await db.execute(
        select(
            models.SupplyContract.id,
            models.SupplyContract.contract_no,
            models.SupplyContract.status,
            models.Customer.name,
            models.SupplyItem.planned_qty,
            models.SupplyItem.unit_price,
        )
        .join(models.SupplyItem, models.SupplyItem.contract_id == models.SupplyContract.id)
        .join(models.Customer, models.Customer.id == models.SupplyContract.customer_id)
        .where(models.SupplyItem.material_id == mid)
        .where(models.SupplyItem.deleted_at.is_(None))
        .order_by(models.SupplyContract.contract_no)
    )).all()
    supply = [{
        "contract_no": r.contract_no,
        "party": r.name,
        "qty": float(r.planned_qty or 0),
        "unit_price": float(r.unit_price or 0),
        "status": r.status,
    } for r in s_rows if _visible(ContractType.SUPPLY, r.id)]

    # ---------- 采购侧：PurchaseItem(material_id) → PurchaseContract → Supplier ----------
    # ⚠️ 0097：软删明细不出现在物资历史（同供货侧口径）。
    p_rows = (await db.execute(
        select(
            models.PurchaseContract.id,
            models.PurchaseContract.contract_no,
            models.PurchaseContract.status,
            models.Supplier.name,
            models.PurchaseItem.planned_qty,
            models.PurchaseItem.unit_price,
        )
        .join(models.PurchaseItem, models.PurchaseItem.contract_id == models.PurchaseContract.id)
        .join(models.Supplier, models.Supplier.id == models.PurchaseContract.supplier_id)
        .where(models.PurchaseItem.material_id == mid)
        .where(models.PurchaseItem.deleted_at.is_(None))
        .order_by(models.PurchaseContract.contract_no)
    )).all()
    purchase = [{
        "contract_no": r.contract_no,
        "party": r.name,
        "qty": float(r.planned_qty or 0),
        "unit_price": float(r.unit_price or 0),
        "status": r.status,
    } for r in p_rows if _visible(ContractType.PURCHASE, r.id)]


    return {
        "material": {
            "id": m.id, "code": m.code, "name": m.name,
            "spec": m.spec, "unit": m.unit,
        },
        "supply": supply,
        "purchase": purchase,
    }


@router.post("/materials", response_model=schemas.MaterialRead, dependencies=[Depends(require_permission("material:write"))])
async def create_material(payload: schemas.MaterialCreate, db: AsyncSession = Depends(get_db)):
    # 名称/型号规格/品牌/单位/类别 手工新增必填（任一为空 → 400），与 Excel 导入行级 failed 口径一致。
    # 注：schema/ORM 字段保持 Optional（兼容编辑局部更新），必填在此路由层强制。
    empty = [lab for k, lab in _MAT_FIELD_LABELS.items() if not (getattr(payload, k) or "").strip()]
    if empty:
        raise HTTPException(status_code=400, detail="物资必填字段缺失：" + "、".join(empty))
    # 手工新建查重：名称+型号规格+品牌+版本 四元组（忽略大小写与全部空白），与 Excel 导入同口径
    dup = await _find_dup_material(db, payload.name, payload.spec, payload.brand, payload.version_tag)
    if dup:
        raise HTTPException(
            status_code=400,
            detail=(
                f"物资重复：名称+型号规格+品牌+版本与编码「{dup.code}」的物资一致（忽略大小写与空格），"
                "请勿重复新建；如为不同批次/版本，请在「版本」填写区分，或用「复制为新编码」"
            ),
        )
    m = models.Material(code=await allocate_no(db, "MATERIAL"), **payload.model_dump())
    db.add(m)
    # D-19：物资树同步——类别叶同事务暂存（根/叶缺失自动补齐），随本 commit 提交。
    await stage_material_category_leaf(db, payload.category or "")
    await db.commit()
    await db.refresh(m)
    return (await _fill_attachments(db, [m]))[0]


@router.patch("/materials/{mid}", response_model=schemas.MaterialRead, dependencies=[Depends(require_permission("material:write"))])
async def update_material(mid: int, payload: schemas.MaterialUpdate, db: AsyncSession = Depends(get_db)):
    m = await db.get(models.Material, mid)
    if not m:
        raise HTTPException(status_code=404, detail="物资不存在")
    new = payload.model_dump(exclude_unset=True)

    # ---- R-0291 P1：编码护栏（G1/G3）与记账模式切换守卫 ----
    if "code" in new:
        norm = normalize_material_code(new["code"])
        if not is_valid_material_code(norm):
            raise HTTPException(
                400, "物资编码只允许 0-9 / A-Z / 短横线，最长 12 位（保存时已统一大写、去空格）"
            )
        if norm != m.code and await _material_has_assets(db, mid):
            raise HTTPException(
                400,
                "该物资已生成实物编码，不能修改编码（实物码前缀会指向不存在的编码）；"
                "请停用后复制新建，并用「替代」指向本物资",
            )
        new["code"] = norm

    if "tracking_mode" in new and new["tracking_mode"] != m.tracking_mode:
        if new["tracking_mode"] == "serial" and await _material_has_stock(db, mid):
            raise HTTPException(400, "该物资仍有非零库存，不能切为「一物一码」；请先清零或走盘点核销")
        if new["tracking_mode"] == "quantity" and await _material_has_assets(db, mid, unclosed_only=True):
            raise HTTPException(400, "该物资仍有未结实物资产，不能退回「数量记账」")

    # 库存单位 = 仓储 / BOM / 流水的唯一记账单位（2026-12-13）：已被合同引用就不许改，
    # 否则同一码下「历史按旧单位、新单据按新单位」，两套量纲都能自圆其说。
    if "unit" in new and (new["unit"] or "").strip() != (m.unit or "").strip():
        if await _material_has_contract_refs(db, mid):
            raise HTTPException(
                400,
                "该物资已被合同明细引用，不能修改库存单位（会让在途与历史变成两套量纲）；"
                "请停用后按新单位复制新建，并用「替代」指向本物资",
            )

    # 编辑查重（命中 400）：四元组，口径同新建
    dup = await _find_dup_material(
        db,
        new.get("name", m.name),
        new.get("spec", m.spec),
        new.get("brand", m.brand),
        exclude_id=mid,
        version_tag=new.get("version_tag", m.version_tag),
    )
    if dup:
        raise HTTPException(
            status_code=400,
            detail=(
                f"物资重复：修改后名称+型号规格+品牌+版本与编码「{dup.code}」的物资一致（忽略大小写与空格）；"
                "如为不同批次/版本，请在「版本」填写区分"
            ),
        )
    # D-19 物资树同步需类别旧值：setattr 前捕获
    old_cat = (m.category or "").strip()
    category_changed = "category" in new and (new.get("category") or "").strip() != old_cat
    for k, v in new.items():
        setattr(m, k, v)
    if category_changed:
        new_cat = (m.category or "").strip()
        if new_cat:
            await stage_material_category_leaf(db, new_cat)   # 新类别建叶
        if old_cat and not await category_still_in_use(db, old_cat, exclude_material_id=mid):
            await stage_drop_category_leaf_if_free(db, old_cat)  # 旧类别无人用则删叶
    await db.commit()
    await db.refresh(m)
    return (await _fill_attachments(db, [m]))[0]


@router.delete("/materials/{mid}", dependencies=[Depends(require_permission("material:write"))])
async def delete_material(mid: int, db: AsyncSession = Depends(get_db)):
    """停用物资（0097 / R-0232 P2 / DEC-3：主数据一律停用、不物理删、编码永不回收）。

    行为变更：原「未被引用才可物理删（连带附件清理/类别叶同步）」改为「一律停用」——
    行保留 ⇒ 历史明细的 material 富化照常、物资历史照常；停用后仅从下拉候选消失。
    （附件与类别叶不再清理：行还在，它们仍属本物资。）
    """
    m = await db.get(models.Material, mid)
    if not m:
        raise HTTPException(status_code=404, detail="物资不存在")
    if not m.is_active:
        raise HTTPException(status_code=400, detail="该物资已停用")
    m.is_active = False
    await db.commit()
    return {"ok": True, "deactivated": mid, "is_active": False}


@router.post("/materials/{mid}/activate", response_model=schemas.MaterialRead,
             dependencies=[Depends(require_permission("material:write"))])
async def activate_material(mid: int, db: AsyncSession = Depends(get_db)):
    """重新启用已停用的物资（与停用对称；编码不回收所以可安全复启）。

    ⚠️ 例外：若本行已被**其它物资**替代（对方的 `supersedes_material_id` 指向本行），
    则永久不可启用（供需匹配方案 v5 §4.2「旧码只退役、不回修」）—— 两代配比同时可选
    会让用户选错。停用（DELETE）不拦：那是退役动作，与启用不对称是刻意的。
    """
    m = await db.get(models.Material, mid)
    if not m:
        raise HTTPException(status_code=404, detail="物资不存在")
    repl = (await db.execute(
        select(models.Material).where(
            models.Material.supersedes_material_id == mid,
            models.Material.id != mid,
        )
    )).scalars().first()
    if repl:
        raise HTTPException(
            status_code=400,
            detail=(
                f"该物资已被「{repl.name}（{repl.code}）」替代，按规则不可再启用（旧码只退役、不回修）；"
                "如需继续该配比请直接使用新编码，或另建新编码"
            ),
        )
    m.is_active = True
    await db.commit()
    await db.refresh(m)
    ret = schemas.MaterialRead.model_validate(m)
    await _fill_attachments(db, [ret])
    return ret


@router.post("/materials/{mid}/refresh-ref-price", response_model=schemas.MaterialRefPriceOut,
             dependencies=[Depends(require_permission("material:write"))])
async def refresh_material_ref_price(
    mid: int, db: AsyncSession = Depends(get_db),
    current_user: models.User = Depends(get_current_user),
):
    """手动刷新参考价（R-0326）。

    🔴 参考价是**只读缓存**，不参与任何记账 —— 它不是成本、不是移动平均。
    详情页点「刷新参考价」调这里；每日批跑走 `ref_price.refresh_all`。
    """
    m = await db.get(models.Material, mid)
    if m is None:
        raise HTTPException(404, "物资不存在")
    out = await ref_price.refresh_material(db, m)
    await db.commit()
    return out


@router.post("/materials/{mid}/copy", response_model=schemas.MaterialRead,
             dependencies=[Depends(require_permission("material:write"))])
async def copy_material(mid: int, payload: schemas.MaterialCopyIn,
                        db: AsyncSession = Depends(get_db),
                        current_user: models.User = Depends(get_current_user)):
    """「复制为新编码（含 BOM）」—— L2 下改变配比的**唯一**合法出口（P1 / B3a）。

    方案 §4.1 第 4 条：没有这个按钮，"新建编码"的成本会高到没人愿意用，最后必然回到
    「偷偷改 BOM」。故一次调用完成：复制属性 + 复制**直接**子件行 + 记替代关系 + 停用旧码。

    行为：
      1. 新行继承源物资的名称/型号规格/品牌/单位/类别（可用入参覆盖），`code` 用新值，
         `supersedes_material_id` = 源 id；
      2. 源物资的**直接子件** BOM 行（`product_material_id = 源 id`）原样复制到新物资，
         `qty_per` 照抄、**`is_active` 照抄**（源里刻意停用的子件不复活）；
      3. 每复制一条 BOM 行写一条 `material_bom_changes(action='add', reason='复制自 {源编码}')`；
      4. `deactivate_source=True` 时停用源物资（**默认不停用**，2026-12-28 走查 M-03 ②）—— 旧码只退役、不回修；
      5. 全程**单事务**、末尾一次 commit。

    ⚠️ 不调用 `bom_edit_state` 守卫：新物资是全新编码（必然 L0），配比复制本来就该放行。
    ⚠️ 源物资**可以是已停用的旧码**（AAA 退役后派生第三个变体 CCC，起点就是 AAA 的 BOM）；
    `deactivate_source=True` 对已停用的源是 no-op。只有「行不存在」才 404。
    """
    src = await db.get(models.Material, mid)
    if src is None:
        raise HTTPException(status_code=404, detail="源物资不存在")

    # R-0291 P1：编码归一化 + 字符集校验（此前只 strip ⇒ 小写/空格能绕过 36 字符集护栏，
    #   建出 `pmp-001` 这种码，实物码前缀会跟着歪）。口径与 PATCH 完全一致。
    # 2026-12-28（走查 M-03 ①）：新编码改为**系统自动分配**（与新建物资同源 `allocate_no`）；
    #   旧客户端显式传入 code 时仍按原规则校验（兼容，不破坏既有脚本/用例）。
    if payload.code and payload.code.strip():
        code = normalize_material_code(payload.code)
        if not is_valid_material_code(code):
            raise HTTPException(
                status_code=400,
                detail="物资编码只允许 0-9 / A-Z / 短横线，最长 12 位（保存时已统一大写、去空格）",
            )
        if await db.scalar(select(models.Material.id).where(models.Material.code == code)):
            raise HTTPException(status_code=400, detail=f"编码「{code}」已存在，请换一个")
    else:
        code = await allocate_no(db, "MATERIAL")

    new_name = payload.name if payload.name is not None else src.name
    new_spec = payload.spec if payload.spec is not None else src.spec
    new_brand = payload.brand if payload.brand is not None else src.brand
    new_unit = payload.unit if payload.unit is not None else src.unit

    # 查重与新建同口径（四元组）：复制时若没改版本/名称，会与源物资撞 → 明确提示改哪个
    dup = await _find_dup_material(db, new_name, new_spec, new_brand, payload.version_tag)
    if dup:
        raise HTTPException(
            status_code=400,
            detail=(
                f"物资重复：名称+型号规格+品牌+版本与编码「{dup.code}」的物资一致"
                f"（忽略大小写与空格）；复制为新编码时请填写不同的版本标签或修改名称/型号规格/品牌"
            ),
        )

    new = models.Material(
        code=code,
        name=new_name, spec=new_spec, brand=new_brand, unit=new_unit,
        category=src.category,
        version_tag=payload.version_tag,
        is_whole_unit=(src.is_whole_unit if payload.is_whole_unit is None else bool(payload.is_whole_unit)),
        # B5-38：schema 已支持 tracking_mode（缺省继承源物资），此前未读取 ⇒ serial 被复制成 quantity
        tracking_mode=(payload.tracking_mode or src.tracking_mode or "quantity"),
        supersedes_material_id=int(src.id),
        is_active=True,
    )
    db.add(new)
    await db.flush()   # 取 new.id（同事务，未提交）

    src_rows = (await db.execute(
        select(models.MaterialBom)
        .where(models.MaterialBom.product_material_id == int(src.id))
        .order_by(models.MaterialBom.id)
    )).scalars().all()
    for r in src_rows:
        row = models.MaterialBom(
            product_material_id=int(new.id),
            component_material_id=int(r.component_material_id),
            qty_per=Decimal(str(r.qty_per)),
            # ⚠️ **照抄**源的启用状态，不能硬编码 True：源里被刻意停用的子件表示「这条不要」，
            # 复活它会让新码看起来是完整配方，静默改变配比语义。
            is_active=bool(r.is_active),
            remark=r.remark,
        )
        db.add(row)
        await db.flush()   # 取 row.id 记留痕
        db.add(_bom_change(
            material_id=int(new.id), bom_row_id=int(row.id), action="add",
            old_qty=None, new_qty=Decimal(str(r.qty_per)),
            reason=f"复制自 {src.code}", actor_id=_actor_id(current_user),
        ))

    if payload.deactivate_source:
        src.is_active = False

    await db.commit()
    await db.refresh(new)
    return (await _fill_attachments(db, [new]))[0]



# ------------------------- 跨子模块共享 helper -------------------------
# BOM（mat_bom）与 Excel 导入（mat_import）都要用：放在父模块，子模块反向 import。
# ⚠️ 父模块**不得** include 子模块（会成环），聚合在 app/main.py。

#: 物资必填字段中文名（写进 400 文案；导入侧同用此表，勿在子模块再写一份）
_MAT_FIELD_LABELS = {"name": "名称", "spec": "型号规格", "brand": "品牌", "unit": "单位", "category": "类别"}


def _norm_key(s: Optional[str]) -> str:
    """归一化（名称/型号规格/品牌/版本通用去重口径）：去全部空白、转小写。

    与批 1 `_norm_spec` 同风格；None/空串归一化为 ""——空值以「确定哨兵」参与
    四元组比对（D12），使「两个四元组全同且含空字段」也能被正确判重。
    """
    if not s:
        return ""
    return re.sub(r"\s+", "", str(s)).lower()


async def _find_dup_material(
    db: AsyncSession,
    name: Optional[str],
    spec: Optional[str],
    brand: Optional[str],
    version_tag: Optional[str] = None,
    exclude_id: Optional[int] = None,
) -> Optional[models.Material]:
    """按「名称+型号规格+品牌+版本」四元组查重（忽略大小写与全部空白，与 Excel 导入同口径）。

    返回命中物资（编辑时排除自身 exclude_id）。用于手工新建 / 编辑时阻止产生重复物资；
    空字段归一化为 '' 参与比对（确定哨兵，与导入判重一致）。
    `version_tag` 是供需匹配 P1 / B1 新增的第四维（方案 §4.0.1 方案 B）：同名+同规格+同品牌
    的两代配比靠版本标签共存；两边都没填版本（"" == ""）仍判重。
    实现取全表逐行 Python 归一化比对（与导入的 seen 集合同构、零 SQL 转义风险）——
    物资库行数小（成百~上千级），全表扫描可接受；若未来行数暴涨需换 DB 侧表达式索引。
    """
    key = (_norm_key(name), _norm_key(spec), _norm_key(brand), _norm_key(version_tag))
    rows = (await db.execute(select(models.Material))).scalars().all()
    for m in rows:
        if exclude_id is not None and m.id == exclude_id:
            continue
        if (_norm_key(m.name), _norm_key(m.spec), _norm_key(m.brand), _norm_key(m.version_tag)) == key:
            return m
    return None


def _actor_id(user: Optional[models.User]) -> Optional[int]:
    """当前操作人 id（写留痕用）；无用户上下文时返回 None（actor_id 可空）。"""
    return int(user.id) if user is not None else None


def _bom_change(*, material_id: int, bom_row_id: Optional[int], action: str,
                old_qty: Optional[Decimal] = None, new_qty: Optional[Decimal] = None,
                reason: Optional[str] = None, actor_id: Optional[int] = None) -> models.MaterialBomChange:
    """构造一条 BOM 变更留痕（调用方负责 add/commit，与业务写同事务）。"""
    return models.MaterialBomChange(
        material_id=int(material_id), bom_row_id=bom_row_id, action=action,
        old_qty=old_qty, new_qty=new_qty,
        reason=(reason or "").strip() or None, actor_id=actor_id,
    )
