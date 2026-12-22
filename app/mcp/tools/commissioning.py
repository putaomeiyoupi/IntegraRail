"""MCP 调试只读工具（PLAN WP7 · 设计 §2.1 / §5.1 / §5.4–§5.6）。

工具：
- ``commissioning_device_search``：按项目节点 / 项目 / 关键词找设备；返回设备列表 +
  ``visible_nodes``（当前账号可见项目节点清单）；传 ``project_id``（项目树根，须可见）时
  附该项目的 ``categories`` / ``locations`` / ``templates`` 扁平列表；
- ``commissioning_device_get``：一台设备的调试档案 —— 设备 + 阶段状态 + 调试记录及明细 +
  模板与模板材料 + 关联资产（只给 id / 资产码，不要求 warehouse:read）。

契约要点
--------
- **权限**：``commissioning:read`` **或** ``commissioning:report``（同 Web ``require_any``）；
  无码 → ``ToolDenied``（审计 ``denied``）；
- **节点级可见性**：``build_project_acl_from_db`` → ``visible_nodes(user.id, ACCESS_READ)``；
  ``None``（未配置授权树）= 全量；``user:manage`` 直通（对齐 ``commissioning.py::_visible_node_ids``，
  未配置授权的树对有码用户开放）；设备/节点不可见一律拒绝（``node_id`` 用「无权查看该节点」，
  设备详情用统一「不存在或无权访问」）；
- **``project_id``**：必须是项目树根（``parent_id IS NULL``）且可见；传该参数时设备按该项目
  子树（∩ 可见节点）过滤，并附 ``categories`` / ``locations`` / ``templates``（项目模板，
  经分类归属；模板只给头部字段，明细走设备详情）；
- **排序/分页**：``id ASC``；``visible_nodes`` 字段固定 ``id/code/name/node_type/parent_id``；
- **字段白名单**：调试域表在 ``app/mcp/fields_commissioning.py``（合并进 ``FIELDS``）；
  用户外键 → username；``performer_display`` 与 Web 同口径（``登录人 / 配合单位人员``）。
"""
from __future__ import annotations

from typing import Any, Optional

from mcp.server.mcpserver.context import Context
from sqlalchemy import func, or_, select

from ... import models
from ...commissioning_perm import ACCESS_READ, build_project_acl_from_db
from ...helpers import like_contains
from ...permissions import ADMIN_CODE, has_permission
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

COMMISSIONING_READ = "commissioning:read"
COMMISSIONING_REPORT = "commissioning:report"

#: ``visible_nodes`` 元素的固定字段（设计 §5.1）
_NODE_BRIEF_KEYS = ("id", "parent_id", "code", "name", "node_type")


# ---------------------------------------------------------------------------
# 校验 / 权限 / 可见节点
# ---------------------------------------------------------------------------
def _require_read(c: McpContext) -> None:
    if not (
        has_permission(c.user, COMMISSIONING_READ)
        or has_permission(c.user, COMMISSIONING_REPORT)
    ):
        deny(f"无权限执行该操作（缺少 {COMMISSIONING_READ} 或 {COMMISSIONING_REPORT}）")


def _opt_id(value: Any, name: str) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        deny(f"{name} 必须是正整数")
    return value


async def _visible_node_ids(db, user) -> Optional[set[int]]:
    """用户可见项目节点集；None = 全量可见（admin 或未配置任何授权树）。"""
    ctx = await build_project_acl_from_db(db)
    if has_permission(user, ADMIN_CODE):
        return None
    return ctx.visible_nodes(user.id, ACCESS_READ)


async def _load_nodes(db) -> list:
    return (
        await db.execute(
            select(models.ProjectNode).order_by(models.ProjectNode.id.asc())
        )
    ).scalars().all()


def _subtree_ids(nodes: list, root_id: int) -> set[int]:
    children_of: dict[int, list[int]] = {}
    for n in nodes:
        if n.parent_id is not None:
            children_of.setdefault(int(n.parent_id), []).append(int(n.id))
    out: set[int] = set()
    stack = [int(root_id)]
    while stack:
        cur = stack.pop()
        if cur in out:
            continue
        out.add(cur)
        stack.extend(children_of.get(cur, []))
    return out


def _root_of(nodes_by_id: dict, node_id: int) -> int:
    cur = int(node_id)
    for _ in range(500):
        node = nodes_by_id.get(cur)
        if node is None or node.parent_id is None:
            return cur
        cur = int(node.parent_id)
    return cur


async def _map_by_id(db, model, ids) -> dict:
    clean = {int(i) for i in ids if i is not None}
    if not clean:
        return {}
    rows = (
        await db.execute(select(model).where(model.id.in_(clean)))
    ).scalars().all()
    return {int(r.id): r for r in rows}


def _performer_display(user_name: Optional[str], performer_name: Optional[str]) -> Optional[str]:
    """``登录人 / 配合单位人员``（与 ``comm_record._performer_display`` 同口径）。"""
    a = (user_name or "").strip()
    b = (performer_name or "").strip()
    if a and b:
        return f"{a} / {b}"
    return a or b or None


# ---------------------------------------------------------------------------
# search：辅助（visible_nodes 元素 / 项目三类扁平表）
# ---------------------------------------------------------------------------
def _brief_nodes(nodes: list, vis: Optional[set[int]]) -> list[dict]:
    """可见项目节点清单（字段固定 id/code/name/node_type/parent_id）。"""
    fields_map = {k: fld.FIELDS["project_nodes"][k] for k in _NODE_BRIEF_KEYS}
    out = []
    for n in nodes:
        if vis is not None and int(n.id) not in vis:
            continue
        out.append(fld.project(n, fields_map))
    return out


async def _project_aux_lists(db, project_id: int) -> dict:
    """项目的分类 / 位置 / 模板扁平列表（模板只给头部字段，明细不展开）。"""
    cats = (
        await db.execute(
            select(models.CommissioningCategory)
            .where(models.CommissioningCategory.project_id == project_id)
            .order_by(
                models.CommissioningCategory.sort_order.asc(),
                models.CommissioningCategory.id.asc(),
            )
        )
    ).scalars().all()
    locs = (
        await db.execute(
            select(models.CommissioningLocation)
            .where(models.CommissioningLocation.project_id == project_id)
            .order_by(
                models.CommissioningLocation.sort_order.asc(),
                models.CommissioningLocation.id.asc(),
            )
        )
    ).scalars().all()
    tpls = []
    cat_ids = [int(c.id) for c in cats]
    if cat_ids:
        tpls = (
            await db.execute(
                select(models.CommissioningTemplate)
                .where(
                    models.CommissioningTemplate.category_id.in_(cat_ids),
                    models.CommissioningTemplate.is_shared.is_(False),
                )
                .order_by(models.CommissioningTemplate.id.asc())
            )
        ).scalars().all()
    cat_map = {int(c.id): c for c in cats}
    return {
        "categories": [fld.project(c, fld.FIELDS["commissioning_categories"]) for c in cats],
        "locations": [fld.project(x, fld.FIELDS["commissioning_locations"]) for x in locs],
        "templates": [
            fld.project(
                t, fld.FIELDS["commissioning_templates"],
                {"commissioning_categories": cat_map},
            )
            for t in tpls
        ],
    }


# ---------------------------------------------------------------------------
# search 主逻辑
# ---------------------------------------------------------------------------
def _device_conds(*, node_id, project_id, q, vis, nodes_by_id, nodes) -> list:
    conds: list[Any] = []
    if node_id is not None:
        if node_id not in nodes_by_id:
            not_found_or_denied()
        if vis is not None and node_id not in vis:
            deny("无权查看该节点")
        conds.append(models.Device.project_node_id == node_id)
    if project_id is not None:
        root = nodes_by_id.get(project_id)
        if root is None:
            not_found_or_denied()
        if root.parent_id is not None:
            deny("project_id 必须是项目树根节点")
        if vis is not None and project_id not in vis:
            deny("无权查看该项目")
        scope = _subtree_ids(nodes, project_id)
        if vis is not None:
            scope &= vis
        conds.append(models.Device.project_node_id.in_(scope))
    if node_id is None and project_id is None and vis is not None:
        conds.append(models.Device.project_node_id.in_(vis))
    kw = str(q or "").strip()
    if kw:
        pat = like_contains(kw)
        conds.append(
            or_(
                models.Device.code.ilike(pat, escape="\\"),
                models.Device.name.ilike(pat, escape="\\"),
                models.Device.model.ilike(pat, escape="\\"),
                models.Device.serial_no.ilike(pat, escape="\\"),
            )
        )
    return conds


async def _device_search_impl(
    c: McpContext,
    *,
    node_id: Optional[int],
    project_id: Optional[int],
    q: str,
    limit: int,
    offset: int,
) -> dict:
    _require_read(c)
    limit = validate_limit(limit)
    offset = validate_offset(offset)
    nid = _opt_id(node_id, "node_id")
    pid = _opt_id(project_id, "project_id")
    db = c.db

    vis = await _visible_node_ids(db, c.user)
    nodes = await _load_nodes(db)
    nodes_by_id = {int(n.id): n for n in nodes}
    conds = _device_conds(
        node_id=nid, project_id=pid, q=q, vis=vis,
        nodes_by_id=nodes_by_id, nodes=nodes,
    )

    total = int(
        (await db.execute(select(func.count()).select_from(models.Device).where(*conds))).scalar_one()
    )
    rows = (
        await db.execute(
            select(models.Device)
            .where(*conds)
            .order_by(models.Device.id.asc())
            .limit(limit)
            .offset(offset)
        )
    ).scalars().all()
    lookups = {
        "project_nodes": await fld.load_project_nodes(db, [r.project_node_id for r in rows]),
        "categories": await _map_by_id(db, models.CommissioningCategory, [r.category_id for r in rows]),
        "templates": await _map_by_id(db, models.CommissioningTemplate, [r.template_id for r in rows]),
        "users": await fld.load_users(db, [r.created_by for r in rows]),
    }
    items = [fld.project(r, fld.FIELDS["devices"], lookups) for r in rows]
    c.hit_count = total
    out = page_envelope(items, total, limit, offset)
    out["visible_nodes"] = _brief_nodes(nodes, vis)
    if pid is not None:
        out.update(await _project_aux_lists(db, pid))
    return out


# ---------------------------------------------------------------------------
# get：设备档案（设备 + 阶段 + 记录及明细 + 模板与材料 + 关联资产）
# ---------------------------------------------------------------------------
def _build_stage_rows(stages: list, states: list) -> list[dict]:
    """阶段状态行：项目阶段（含停用）+ 该设备的结论（无结论行 = pending）。"""
    state_by_stage = {int(st.stage_id): st for st in states}
    out: list[dict] = []
    for s in stages:
        base = fld.project(s, fld.FIELDS["commissioning_stages"])
        st = state_by_stage.get(int(s.id))
        stp = (
            fld.project(st, fld.FIELDS["commissioning_device_stage_states"])
            if st is not None
            else None
        )
        out.append({
            "stage_id": base["id"],
            "name": base["name"],
            "code": base["code"],
            "sort_order": base["sort_order"],
            "is_active": base["is_active"],
            "status": stp["status"] if stp is not None else "pending",
            "reopen_from": stp["reopen_from"] if stp is not None else None,
        })
    return out


async def _build_record_rows(db, records: list, stage_lookup: dict) -> list[dict]:
    if not records:
        return []
    rec_ids = [int(r.id) for r in records]
    item_rows = (
        await db.execute(
            select(models.CommissioningRecordItem)
            .where(models.CommissioningRecordItem.record_id.in_(rec_ids))
            .order_by(
                models.CommissioningRecordItem.record_id.asc(),
                models.CommissioningRecordItem.item_no.asc(),
            )
        )
    ).scalars().all()
    items_by_rec: dict[int, list[dict]] = {}
    for it in item_rows:
        items_by_rec.setdefault(int(it.record_id), []).append(
            fld.project(it, fld.FIELDS["commissioning_record_items"])
        )
    users = await fld.load_users(
        db, [r.performed_by for r in records] + [r.created_by for r in records]
    )
    lk = {"stages": stage_lookup, "users": users}
    out: list[dict] = []
    for r in records:
        row = fld.project(r, fld.FIELDS["commissioning_records"], lk)
        row["performer_display"] = _performer_display(
            users.get(r.performed_by) if r.performed_by else None, r.performer_name
        )
        row["items"] = items_by_rec.get(int(r.id), [])
        out.append(row)
    return out


async def _build_template_out(db, dev: models.Device, tpls: dict, cats: dict):
    if not dev.template_id:
        return None
    tpl = tpls.get(int(dev.template_id))
    if tpl is None:
        tpl = await db.get(models.CommissioningTemplate, int(dev.template_id))
    if tpl is None:
        return None
    cat = cats.get(tpl.category_id)
    if cat is None and tpl.category_id:
        cat = await db.get(models.CommissioningCategory, int(tpl.category_id))
    row = fld.project(
        tpl, fld.FIELDS["commissioning_templates"],
        {"commissioning_categories": ({int(tpl.category_id): cat} if cat is not None else {})},
    )
    mats = (
        await db.execute(
            select(models.CommissioningTemplateMaterial)
            .where(models.CommissioningTemplateMaterial.template_id == tpl.id)
            .order_by(models.CommissioningTemplateMaterial.id.asc())
        )
    ).scalars().all()
    mat_lk = {"materials": await fld.load_materials(db, [m.material_id for m in mats])}
    row["materials"] = [
        fld.project(m, fld.FIELDS["commissioning_template_materials"], mat_lk) for m in mats
    ]
    return row


async def _build_segment_rows(db, device_id: int) -> list[dict]:
    segs = (
        await db.execute(
            select(models.CommissioningDeviceAsset)
            .where(models.CommissioningDeviceAsset.device_id == device_id)
            .order_by(
                models.CommissioningDeviceAsset.seq.asc(),
                models.CommissioningDeviceAsset.id.asc(),
            )
        )
    ).scalars().all()
    lk = {
        "assets": await fld.load_assets(db, [s.asset_id for s in segs]),
        "users": await fld.load_users(
            db, [s.installed_by for s in segs] + [s.removed_by for s in segs]
        ),
    }
    return [fld.project(s, fld.FIELDS["commissioning_device_assets"], lk) for s in segs]


async def _device_get_impl(c: McpContext, *, device_id: int) -> dict:
    _require_read(c)
    if isinstance(device_id, bool) or not isinstance(device_id, int) or device_id <= 0:
        deny("device_id 必须是正整数")
    db = c.db
    dev = await db.get(models.Device, device_id)
    if dev is None:
        not_found_or_denied()
    vis = await _visible_node_ids(db, c.user)
    if vis is not None and int(dev.project_node_id) not in vis:
        not_found_or_denied()
    c.target_id = int(dev.id)

    nodes = await _load_nodes(db)
    nodes_by_id = {int(n.id): n for n in nodes}
    cats = await _map_by_id(db, models.CommissioningCategory, [dev.category_id])
    tpls = await _map_by_id(db, models.CommissioningTemplate, [dev.template_id])
    users = await fld.load_users(db, [dev.created_by])
    device_out = fld.project(
        dev, fld.FIELDS["devices"],
        {"project_nodes": nodes_by_id, "categories": cats, "templates": tpls, "users": users},
    )

    root_id = _root_of(nodes_by_id, int(dev.project_node_id))
    stages = (
        await db.execute(
            select(models.CommissioningStage)
            .where(models.CommissioningStage.project_id == root_id)
            .order_by(
                models.CommissioningStage.sort_order.asc(),
                models.CommissioningStage.id.asc(),
            )
        )
    ).scalars().all()
    states = (
        await db.execute(
            select(models.CommissioningDeviceStageState).where(
                models.CommissioningDeviceStageState.device_id == device_id
            )
        )
    ).scalars().all()
    records = (
        await db.execute(
            select(models.CommissioningRecord)
            .where(models.CommissioningRecord.device_id == device_id)
            .order_by(models.CommissioningRecord.id.desc())
        )
    ).scalars().all()

    stage_lookup = {int(s.id): s for s in stages}
    missing = {
        int(r.stage_id) for r in records
        if r.stage_id and int(r.stage_id) not in stage_lookup
    }
    if missing:
        stage_lookup.update(await _map_by_id(db, models.CommissioningStage, missing))

    c.hit_count = 1
    return {
        "device": device_out,
        "stages": _build_stage_rows(stages, states),
        "records": await _build_record_rows(db, records, stage_lookup),
        "template": await _build_template_out(db, dev, tpls, cats),
        "assets": await _build_segment_rows(db, device_id),
    }


# ---------------------------------------------------------------------------
# 工具入口（SDK 注入 ctx: Context；注册在 app/mcp/tools/__init__.py）
# ---------------------------------------------------------------------------
async def commissioning_device_search(
    ctx: Context,
    node_id: Optional[int] = None,
    project_id: Optional[int] = None,
    q: str = "",
    limit: int = 20,
    offset: int = 0,
) -> dict:
    """调试台账有哪些设备：按项目节点 / 项目 / 关键词找设备，并返回我能看的项目节点清单。

    - `node_id`：只看挂在该项目节点上的设备（节点不存在或不可见 → 拒绝）；
    - `project_id`：项目树根节点 id（须是根且可见；传该参数时设备按该项目子树 ∩ 可见节点过滤），
      并附加该项目的 `categories`（系统分类树扁平）、`locations`（位置树扁平）、
      `templates`（项目模板，经分类归属；只给头部字段，明细走设备详情）；
    - `q`：匹配设备编号 / 名称 / 型号 / 序列号（不区分大小写包含匹配）；
    - `limit`：1..100（默认 20），`offset` ≥ 0；按 id 升序；翻页把 `offset` 设为 `next_offset`；
    - 可见性：节点级 ACL（`visible_nodes`；未配置授权树 = 全量；`user:manage` 直通）；
    - 返回 `{items, total, limit, offset, has_more, next_offset, visible_nodes[, categories,
      locations, templates]}`；`visible_nodes` 元素字段 `id/code/name/node_type/parent_id`；
    - 需要 `commissioning:read` 或 `commissioning:report` 权限。
    """
    return await run_business_tool(
        "commissioning_device_search",
        headers=ctx.headers,
        params={
            "node_id": node_id, "project_id": project_id, "q": q,
            "limit": limit, "offset": offset,
        },
        fn=lambda c: _device_search_impl(
            c, node_id=node_id, project_id=project_id, q=q, limit=limit, offset=offset
        ),
    )


async def commissioning_device_get(ctx: Context, device_id: int) -> dict:
    """打开一台设备的调试档案：设备 + 阶段状态 + 调试记录及明细 + 模板与材料 + 关联资产。

    - `device_id`：设备 id；不存在或节点不可见 → 同一报错「不存在或无权访问」；
    - 返回 `{device, stages, records, template, assets}`：
      · `device`：设备台账字段（`id/code/name/model/serial_no/project_node_name/category_name/
        template_name/install_location/status/is_frozen/is_void/asset_external` 等）；
      · `stages`：本项目全部阶段（含停用）逐阶段 `{stage_id, name, code, sort_order, is_active,
        status, reopen_from}`（无结论行时 `status="pending"`）；
      · `records`：调试记录（`id DESC`，最近在前），每条 `{record_no, stage_name, performed_at,
        performed_by_name, performer_name, performer_display, result, summary, device_asset_id,
        created_at, items:[{item_no, item_name, result, note, test_data}]}`；
      · `template`：设备来源模板（可 null）的头部字段 + `materials`（适用物料，含
        material_code/name/spec/unit）；
      · `assets`：关联实物装配段（`commissioning_device_assets`，按 seq 升序；含 asset_id /
        asset_code / seq / installed_*/removed_*/remove_reason/note；**不要求 warehouse:read**）；
    - 需要 `commissioning:read` 或 `commissioning:report` 权限 + 节点可见。
    """
    return await run_business_tool(
        "commissioning_device_get",
        headers=ctx.headers,
        params={"device_id": device_id},
        fn=lambda c: _device_get_impl(c, device_id=device_id),
    )
