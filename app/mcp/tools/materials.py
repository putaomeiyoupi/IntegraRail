"""MCP 物资主数据只读工具（PLAN WP5 · 设计 §2.1 / §5.1 / §5.5–§5.7）。

工具：
- ``material_search``：按关键字 / 类别找物资，返回摘要列表；
- ``material_get``：打开一个物资 → 物资详情 + BOM 组成 + 被替代关系 + BOM 变更历史。

契约要点
--------
- **权限**：``material:read``（与 Web ``GET /materials`` / ``GET /materials/{mid}/bom`` 同码）；
  无行级过滤（主数据全量），无码 → ``ToolDenied``（审计 ``denied``）；
- **字段白名单**：``FIELDS["materials"]`` / ``["material_boms"]`` / ``["material_bom_changes"]``；
  ``material_search`` 只给摘要（不含 photo_url / doc_url / 时间戳，控 token 预算），
  ``material_get`` 给全字段；
- **排序**：``material_search`` 按 ``id ASC``（设计 §5.2 统一约定）；BOM 组成按 ``id ASC``；
  BOM 变更历史按 ``id DESC``（最近变更在前），分页信封可翻页；
- **BOM**：返回该物资作为父件的全部 BOM 行（含停用行，带 ``is_active`` 标记，供恢复判读）；
- **被替代关系**：``supersedes``（本物资 `supersedes_material_id` 指向的物资，摘要）与
  ``superseded_by``（`supersedes_material_id` 指向本物资的物资列表，摘要）；
- **脱敏**：不脱敏（设计 §5.7）。
"""
from __future__ import annotations

from typing import Any

from mcp.server.mcpserver.context import Context
from sqlalchemy import func, or_, select

from ... import models
from ...helpers import like_contains
from ...permissions import has_permission
from .. import fields as fld
from ..context import (
    McpContext,
    deny,
    not_found_or_denied,
    page_envelope,
    run_business_tool,
    validate_limit,
    validate_offset,
)

MATERIAL_READ = "material:read"

#: `material_search` 摘要字段（对应 FIELDS["materials"] 键；不含 photo_url / doc_url / 时间戳）
SUMMARY_KEYS = (
    "id", "code", "name", "spec", "brand", "unit", "category",
    "version_tag", "supersedes_material_id", "is_whole_unit", "tracking_mode",
    "is_active", "ref_price", "ref_price_base", "ref_price_at",
)
_SUMMARY_FIELDS: dict[str, Any] = {k: fld.FIELDS["materials"][k] for k in SUMMARY_KEYS}

#: 「被替代关系」里引用的对方物资摘要（足够辨识版本/停用，不展开大字段）
RELATED_KEYS = (
    "id", "code", "name", "spec", "brand", "unit",
    "version_tag", "is_active", "is_whole_unit", "tracking_mode",
)
_RELATED_FIELDS: dict[str, Any] = {k: fld.FIELDS["materials"][k] for k in RELATED_KEYS}


async def _material_search_impl(
    c: McpContext, *, q: str, category: str, limit: int, offset: int
) -> dict:
    if not has_permission(c.user, MATERIAL_READ):
        deny(f"无权限执行该操作（缺少 {MATERIAL_READ}）")
    limit = validate_limit(limit)
    offset = validate_offset(offset)

    conds: list[Any] = []
    kw = str(q or "").strip()
    if kw:
        pat = like_contains(kw)
        conds.append(
            or_(
                models.Material.code.ilike(pat, escape="\\"),
                models.Material.name.ilike(pat, escape="\\"),
                models.Material.spec.ilike(pat, escape="\\"),
                models.Material.brand.ilike(pat, escape="\\"),
            )
        )
    cat = str(category or "").strip()
    if cat:
        # 物资类别是单字段字符串（materials.category），按类别名精确匹配
        conds.append(models.Material.category == cat)

    total = int(
        (
            await c.db.execute(select(func.count()).select_from(models.Material).where(*conds))
        ).scalar_one()
    )
    rows = (
        await c.db.execute(
            select(models.Material)
            .where(*conds)
            .order_by(models.Material.id.asc())
            .limit(limit)
            .offset(offset)
        )
    ).scalars().all()
    items = [fld.project(m, _SUMMARY_FIELDS) for m in rows]
    c.hit_count = total
    return page_envelope(items, total, limit, offset)


async def _material_get_impl(
    c: McpContext,
    *,
    material_id: int,
    bom_change_limit: int,
    bom_change_offset: int,
) -> dict:
    if not has_permission(c.user, MATERIAL_READ):
        deny(f"无权限执行该操作（缺少 {MATERIAL_READ}）")
    if isinstance(material_id, bool) or not isinstance(material_id, int) or material_id <= 0:
        deny("material_id 必须是正整数")
    limit = validate_limit(bom_change_limit, name="bom_change_limit")
    offset = validate_offset(bom_change_offset, name="bom_change_offset")

    material = await c.db.get(models.Material, material_id)
    if material is None:
        not_found_or_denied()
    c.target_id = int(material.id)

    # BOM 组成：该物资作为父件的全部行（含停用，带 is_active），按 id ASC
    bom_rows = (
        await c.db.execute(
            select(models.MaterialBom)
            .where(models.MaterialBom.product_material_id == material.id)
            .order_by(models.MaterialBom.id.asc())
        )
    ).scalars().all()
    component_ids = [r.component_material_id for r in bom_rows]
    lookups = {"materials": await fld.load_materials(c.db, component_ids)}
    bom = [fld.project(r, fld.FIELDS["material_boms"], lookups) for r in bom_rows]

    # 被替代关系：本物资替代了谁（supersedes）+ 谁替代了本物资（superseded_by）
    supersedes = None
    if material.supersedes_material_id:
        src = await c.db.get(models.Material, int(material.supersedes_material_id))
        if src is not None:
            supersedes = fld.project(src, _RELATED_FIELDS)
    successors = (
        await c.db.execute(
            select(models.Material)
            .where(models.Material.supersedes_material_id == material.id)
            .order_by(models.Material.id.asc())
        )
    ).scalars().all()
    superseded_by = [fld.project(m, _RELATED_FIELDS) for m in successors]

    # BOM 变更历史：按 id DESC（最近变更在前），分页信封
    change_where = models.MaterialBomChange.material_id == material.id
    change_total = int(
        (
            await c.db.execute(
                select(func.count()).select_from(models.MaterialBomChange).where(change_where)
            )
        ).scalar_one()
    )
    change_rows = (
        await c.db.execute(
            select(models.MaterialBomChange)
            .where(change_where)
            .order_by(models.MaterialBomChange.id.desc())
            .limit(limit)
            .offset(offset)
        )
    ).scalars().all()
    users = await fld.load_users(c.db, [r.actor_id for r in change_rows])
    changes = [
        fld.project(r, fld.FIELDS["material_bom_changes"], {"users": users})
        for r in change_rows
    ]

    c.hit_count = len(bom) + len(changes)
    return {
        "material": fld.project(material, fld.FIELDS["materials"]),
        "bom": bom,
        "supersedes": supersedes,
        "superseded_by": superseded_by,
        "bom_changes": page_envelope(changes, change_total, limit, offset),
    }


async def material_search(
    ctx: Context,
    q: str = "",
    category: str = "",
    limit: int = 20,
    offset: int = 0,
) -> dict:
    """找物资：按名称/规格/品牌/编码或类别列出物资摘要（编码、型号、单位、参考价）。

    - `q`：匹配编码 / 名称 / 规格 / 品牌（不区分大小写包含匹配）；
    - `category`：物资类别名（`materials.category`，精确匹配；留空 = 全部类别）；
    - `limit`：1..100（默认 20）；`offset` ≥ 0；按 id 升序，翻页把 `offset` 设为上次响应的
      `next_offset`，直到 `has_more=false`；
    - 返回摘要字段：id/code/name/spec/brand/unit/category/version_tag/
      supersedes_material_id/is_whole_unit/tracking_mode/is_active/
      ref_price/ref_price_base/ref_price_at（不含 photo_url/doc_url，看详情用 `material_get`）；
    - 含停用物资（`is_active=false` 可辨）；需要 `material:read` 权限（无行级过滤）；
    - 返回 `{items, total, limit, offset, has_more, next_offset}`。
    """
    return await run_business_tool(
        "material_search",
        headers=ctx.headers,
        params={"q": q, "category": category, "limit": limit, "offset": offset},
        fn=lambda c: _material_search_impl(
            c, q=q, category=category, limit=limit, offset=offset
        ),
    )


async def material_get(
    ctx: Context,
    material_id: int,
    bom_change_limit: int = 20,
    bom_change_offset: int = 0,
) -> dict:
    """打开一个物资：物资详情 + BOM 组成 + 被替代关系 + BOM 变更历史。

    - `material_id`：物资 id；不存在与无权访问同一报错「不存在或无权访问」；
    - `bom_change_limit`：1..100（默认 20）；`bom_change_offset` ≥ 0；只作用于 `bom_changes`；
    - 返回 `{material, bom, supersedes, superseded_by, bom_changes}`：
      · `material`：物资全字段（含 photo_url/doc_url/ref_price*/version_tag/tracking_mode 等）；
      · `bom`：该物资作为父件的 BOM 行（含停用行，`is_active` 标记），每行带组件
        `component_code/name/spec/unit` 与 `qty_per`，按 id 升序；
      · `supersedes`：本物资替代的旧物资摘要（`supersedes_material_id` 指向者，无则 null）；
      · `superseded_by`：替代本物资的物资摘要列表（按 id 升序）；
      · `bom_changes`：BOM 变更历史分页信封 `{items, total, limit, offset, has_more, next_offset}`，
        按 id 降序（最近变更在前），每行含 action/old_qty/new_qty/reason/actor_name/created_at；
    - 需要 `material:read` 权限（无行级过滤）；业务字段不脱敏。
    """
    return await run_business_tool(
        "material_get",
        headers=ctx.headers,
        params={
            "material_id": material_id,
            "bom_change_limit": bom_change_limit,
            "bom_change_offset": bom_change_offset,
        },
        fn=lambda c: _material_get_impl(
            c,
            material_id=material_id,
            bom_change_limit=bom_change_limit,
            bom_change_offset=bom_change_offset,
        ),
    )
