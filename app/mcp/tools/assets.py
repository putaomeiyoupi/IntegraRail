"""MCP 资产（一物一码）只读工具（PLAN WP6 · 设计 §2.1 / §5.1 / §5.4–§5.7）。

工具：
- ``asset_search``：按资产码 / 物料 / 序列号 / 状态 / 仓库 / 合同找实物；
- ``asset_get``：打开一个实物 → 资产信息 + 来源/去向单据 + 父子件 + 成本变更 +
  标签补打 + 调试安装段（调试段按设计 §5.4 三重判定，不满足时为空 + ``notes``）。

契约要点
--------
- **权限**：``warehouse:read``（与 Web ``GET /assets`` 同码）；无行级过滤；无码 → ``ToolDenied``；
- **调试段（§5.4）**：直接复用 ``routers/comm_asset.py::asset_commissioning_block``
  （**不在 MCP 重写判定**）—— 该函数内部判 `commissioning:read` 或 `commissioning:report`
  + 设备项目节点读 ACL（`build_project_acl_from_db` / `device_allowed`），无权限返回 `None`。
  MCP 侧：`None` ⇒ `commissioning = {"segments": []}` 且 `notes` 说明「无调试查看权限」；
  不整体报错；
- **来源/去向单据**：`asset.inbound_doc_type/id`、`outbound_doc_type/id` 与 `wh_doc_assets`
  关联行，单号现查（`_doc_no_map`），不落冗余；
- **字段白名单**：``FIELDS["inventory_assets"]`` / `["asset_cost_changes"]` /
  `["asset_label_reprints"]` / `["wh_doc_assets"]`；用户外键 → username。
"""
from __future__ import annotations

from typing import Any, Optional

from mcp.server.mcpserver.context import Context
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ... import models
from ...constants import ASSET_STATUSES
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

WAREHOUSE_READ = "warehouse:read"

#: 资产单据引用里的 `doc_type` → (模型, 单号列名)（对齐 wh_asset._DOC_MODEL_BY_TYPE）
_DOC_MODEL_BY_TYPE: dict[str, tuple[Any, str]] = {
    "inbound": (models.WhInboundOrder, "order_no"),
    "outbound": (models.WhOutboundOrder, "order_no"),
    "movement": (models.WhTransferOrder, "order_no"),
    "transfer": (models.WhTransferOrder, "order_no"),
    "assembly": (models.AssemblyOrder, "order_no"),
    "stocktake": (models.WhStocktakeOrder, "order_no"),
    "transfer_record": (models.TransferRecord, "transfer_no"),
    # B5-09：供货到货建码写 doc_type="supply_arrival"（doc_id=SupplyShipment.id）⇒ 现查到货单号
    "supply_arrival": (models.SupplyShipment, "shipment_no"),
}

#: 调试段无权限时的说明（写入响应 `notes`，见设计 §5.2/§5.4）
_NO_COMMISSIONING_NOTE = (
    "无调试查看权限：需要 commissioning:read 或 commissioning:report，"
    "且设备所在项目节点可见"
)


def _require_read(c: McpContext) -> None:
    if not has_permission(c.user, WAREHOUSE_READ):
        deny(f"无权限执行该操作（缺少 {WAREHOUSE_READ}）")


def _opt_id(value: Any, name: str) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        deny(f"{name} 必须是正整数")
    return value


async def _asset_lookups(db: AsyncSession, rows: list) -> dict:
    return {
        "materials": await fld.load_materials(db, [r.material_id for r in rows]),
        "warehouses": await fld.load_warehouses(db, [r.warehouse_id for r in rows]),
        "locations": await fld.load_locations(db, [r.location_id for r in rows]),
        "customers": await fld.load_customers(db, [r.customer_id for r in rows]),
        "project_nodes": await fld.load_project_nodes(db, [r.project_node_id for r in rows]),
        "supply_contracts": await fld.load_supply_contracts(
            db, [r.contract_id for r in rows] + [r.allocated_supply_contract_id for r in rows]
        ),
        "purchase_contracts": await fld.load_purchase_contracts(
            db, [r.inbound_purchase_contract_id for r in rows]
        ),
    }


async def _doc_no_map(db: AsyncSession, keys: set[tuple[str, int]]) -> dict[tuple[str, int], str]:
    """批量现查 `(doc_type, doc_id) → 单号`（未知 doc_type 忽略，单号返回 None）。"""
    by_type: dict[str, set[int]] = {}
    for doc_type, doc_id in keys:
        if doc_type and doc_id:
            by_type.setdefault(doc_type, set()).add(int(doc_id))
    out: dict[tuple[str, int], str] = {}
    for doc_type, ids in by_type.items():
        spec = _DOC_MODEL_BY_TYPE.get(doc_type)
        if spec is None:
            continue
        model, no_attr = spec
        col = getattr(model, no_attr)
        for rid, no in (
            await db.execute(select(model.id, col).where(model.id.in_(ids)))
        ).all():
            out[(doc_type, int(rid))] = no
    return out


def _asset_search_conds(
    *, q: str, status: str, warehouse_id: Optional[int], contract_id: Optional[int]
) -> list:
    conds: list[Any] = []
    if status:
        conds.append(models.InventoryAsset.status == status)
    if warehouse_id is not None:
        conds.append(models.InventoryAsset.warehouse_id == warehouse_id)
    if contract_id is not None:
        conds.append(models.InventoryAsset.contract_id == contract_id)
    kw = str(q or "").strip()
    if kw:
        pat = like_contains(kw)
        conds.append(
            or_(
                models.InventoryAsset.asset_code.ilike(pat, escape="\\"),
                models.InventoryAsset.vendor_serial.ilike(pat, escape="\\"),
                models.InventoryAsset.material_code_snapshot.ilike(pat, escape="\\"),
                models.Material.name.ilike(pat, escape="\\"),
            )
        )
    return conds


async def _asset_search_impl(
    c: McpContext,
    *,
    q: str,
    status: str,
    warehouse_id: Optional[int],
    contract_id: Optional[int],
    limit: int,
    offset: int,
) -> dict:
    _require_read(c)
    limit = validate_limit(limit)
    offset = validate_offset(offset)
    wid = _opt_id(warehouse_id, "warehouse_id")
    cid = _opt_id(contract_id, "contract_id")
    st = str(status or "").strip()
    if st and st not in ASSET_STATUSES:
        deny("status 仅支持 " + " / ".join(ASSET_STATUSES))
    conds = _asset_search_conds(q=q, status=st, warehouse_id=wid, contract_id=cid)

    total = int(
        (
            await c.db.execute(
                select(func.count()).select_from(models.InventoryAsset)
                .join(models.Material, models.Material.id == models.InventoryAsset.material_id)
                .where(*conds)
            )
        ).scalar_one()
    )
    rows = (
        await c.db.execute(
            select(models.InventoryAsset)
            .join(models.Material, models.Material.id == models.InventoryAsset.material_id)
            .where(*conds)
            .order_by(models.InventoryAsset.id.asc())
            .limit(limit)
            .offset(offset)
        )
    ).scalars().all()
    lookups = await _asset_lookups(c.db, rows)
    items = [fld.project(r, fld.FIELDS["inventory_assets"], lookups) for r in rows]
    c.hit_count = total
    return page_envelope(items, total, limit, offset)


def _peer(row: Any, material_name: Optional[str]) -> dict:
    """父件 / 子件轻量引用（组装关系）。"""
    return {
        "id": int(row.id),
        "asset_code": row.asset_code,
        "material_code_snapshot": row.material_code_snapshot,
        "material_name": material_name,
        "status": row.status,
    }


def _doc_ref(
    doc_type: Optional[str], doc_id: Optional[int],
    no_map: dict[tuple[str, int], str], at: Any,
) -> Optional[dict]:
    if not doc_type or not doc_id:
        return None
    return {
        "doc_type": doc_type,
        "doc_id": int(doc_id),
        "doc_no": no_map.get((doc_type, int(doc_id))),
        "at": fld.json_safe(at),
    }


async def _asset_cost_reprint_rows(
    db: AsyncSession, asset_id: int,
) -> tuple[list[dict], list[dict]]:
    """成本变更 + 标签补打（各按 id 降序，最近在前）。"""
    costs = (
        await db.execute(
            select(models.AssetCostChange)
            .where(models.AssetCostChange.asset_id == asset_id)
            .order_by(models.AssetCostChange.id.desc())
        )
    ).scalars().all()
    cost_users = await fld.load_users(db, [x.changed_by for x in costs])
    cost_items = [
        fld.project(x, fld.FIELDS["asset_cost_changes"], {"users": cost_users}) for x in costs
    ]
    reprints = (
        await db.execute(
            select(models.AssetLabelReprint)
            .where(models.AssetLabelReprint.asset_id == asset_id)
            .order_by(models.AssetLabelReprint.id.desc())
        )
    ).scalars().all()
    reprint_users = await fld.load_users(db, [x.reprinted_by for x in reprints])
    reprint_items = [
        fld.project(x, fld.FIELDS["asset_label_reprints"], {"users": reprint_users})
        for x in reprints
    ]
    return cost_items, reprint_items


async def _asset_doc_refs(
    db: AsyncSession, asset: Any,
) -> tuple[list[dict], Optional[dict], Optional[dict]]:
    """单据引用：`wh_doc_assets` 关联行 + 资产自身入/出库单据（单号现查）。"""
    link_rows = (
        await db.execute(
            select(models.WhDocAsset)
            .where(models.WhDocAsset.asset_id == asset.id)
            .order_by(models.WhDocAsset.id.desc())
        )
    ).scalars().all()
    keys: set[tuple[str, int]] = {
        (l.doc_type, int(l.doc_id)) for l in link_rows if l.doc_type and l.doc_id
    }
    if asset.inbound_doc_type and asset.inbound_doc_id:
        keys.add((asset.inbound_doc_type, int(asset.inbound_doc_id)))
    if asset.outbound_doc_type and asset.outbound_doc_id:
        keys.add((asset.outbound_doc_type, int(asset.outbound_doc_id)))
    no_map = await _doc_no_map(db, keys)

    docs = []
    for l in link_rows:
        row = fld.project(l, fld.FIELDS["wh_doc_assets"], {"assets": {int(asset.id): asset}})
        row["doc_no"] = no_map.get((l.doc_type, int(l.doc_id)))
        docs.append(row)
    inbound = _doc_ref(asset.inbound_doc_type, asset.inbound_doc_id, no_map, asset.inbound_at)
    outbound = _doc_ref(asset.outbound_doc_type, asset.outbound_doc_id, no_map, asset.outbound_at)
    return docs, inbound, outbound


async def _asset_parent_children(
    db: AsyncSession, asset: Any,
) -> tuple[Optional[dict], list[dict]]:
    """组装关系：父件（parent_asset_id）与子件（parent_asset_id == 本 id）。"""
    parent = None
    if asset.parent_asset_id:
        p = await db.get(models.InventoryAsset, int(asset.parent_asset_id))
        if p is not None:
            pmat = await db.get(models.Material, int(p.material_id))
            parent = _peer(p, pmat.name if pmat is not None else None)
    child_rows = (
        await db.execute(
            select(models.InventoryAsset)
            .where(models.InventoryAsset.parent_asset_id == asset.id)
            .order_by(models.InventoryAsset.id.asc())
        )
    ).scalars().all()
    child_mats = await fld.load_materials(db, [x.material_id for x in child_rows])
    children = [
        _peer(x, child_mats[x.material_id].name if x.material_id in child_mats else None)
        for x in child_rows
    ]
    return parent, children


async def _asset_get_impl(c: McpContext, *, asset_id: int) -> dict:
    _require_read(c)
    if isinstance(asset_id, bool) or not isinstance(asset_id, int) or asset_id <= 0:
        deny("asset_id 必须是正整数")
    db = c.db
    asset = await db.get(models.InventoryAsset, asset_id)
    if asset is None:
        not_found_or_denied()
    c.target_id = int(asset.id)

    asset_out = fld.project(
        asset, fld.FIELDS["inventory_assets"], await _asset_lookups(db, [asset])
    )
    cost_items, reprint_items = await _asset_cost_reprint_rows(db, int(asset.id))
    docs, inbound, outbound = await _asset_doc_refs(db, asset)
    parent, children = await _asset_parent_children(db, asset)

    # 调试安装段（设计 §5.4 三重判定：复用 comm_asset 既有实现，不重写）
    from ...routers.comm_asset import asset_commissioning_block

    notes: list[str] = []
    block = await asset_commissioning_block(db, int(asset.id), c.user)
    if block is None:
        commissioning: dict = {"segments": []}
        notes.append(_NO_COMMISSIONING_NOTE)
    else:
        commissioning = block.model_dump(mode="json")

    c.hit_count = 1
    out: dict[str, Any] = {
        "asset": asset_out,
        "inbound": inbound,
        "outbound": outbound,
        "docs": docs,
        "parent": parent,
        "children": children,
        "cost_changes": cost_items,
        "reprints": reprint_items,
        "commissioning": commissioning,
    }
    if notes:
        out["notes"] = notes
    return out

# ---------------------------------------------------------------------------
# 工具入口（SDK 注入 ctx: Context；注册在 app/mcp/tools/__init__.py）
# ---------------------------------------------------------------------------
async def asset_search(
    ctx: Context,
    q: str = "",
    status: str = "",
    warehouse_id: Optional[int] = None,
    contract_id: Optional[int] = None,
    limit: int = 20,
    offset: int = 0,
) -> dict:
    """找一物一码的实物：按资产码 / 物料 / 序列号 / 状态 / 仓库 / 合同找资产。

    - `q`：匹配资产码 / 厂商序列号 / 物料编码快照 / 物料名称（包含匹配）；
    - `status`：实物状态，空 = 全部；合法值：in_stock / in_transit / delivered / consumed /
      missing / scrapped / pending_inspection / disassembled（非法 → 报错）；
    - `warehouse_id` / `contract_id`：按当前仓库 / 当前归属供货合同过滤；
    - 按 id 升序；`limit` 1..100（默认 20），`offset` ≥ 0；翻页用 `next_offset`；
    - 返回 `{items, total, limit, offset, has_more, next_offset}`；每行含 asset_code、
      material_*、warehouse_name、location_name、status、unit_cost、vendor_serial、
      customer_name、contract_no、project_node_name、inbound/outbound_doc_* 等；
    - 需要 `warehouse:read` 权限。
    """
    return await run_business_tool(
        "asset_search",
        headers=ctx.headers,
        params={
            "q": q, "status": status, "warehouse_id": warehouse_id,
            "contract_id": contract_id, "limit": limit, "offset": offset,
        },
        fn=lambda c: _asset_search_impl(
            c, q=q, status=status, warehouse_id=warehouse_id,
            contract_id=contract_id, limit=limit, offset=offset,
        ),
    )


async def asset_get(ctx: Context, asset_id: int) -> dict:
    """打开一个实物（以码为线索）：资产信息、来源/去向单据、父子件、成本变更、补打、调试安装段。

    - `asset_id`：实物 id；不存在与无权访问同一报错「不存在或无权访问」；
    - 返回 `{asset, inbound, outbound, docs, parent, children, cost_changes, reprints,
      commissioning[, notes]}`：
      · `asset`：`inventory_assets` 全字段（含 warehouse_name/location_name/material_*、
        status、unit_cost、customer_name、contract_no、project_node_name、delivery_* 等）；
      · `inbound` / `outbound`：资产自身入/出库单据引用 `{doc_type, doc_id, doc_no, at}`（可 null）；
      · `docs`：`wh_doc_assets` 关联行（带 doc_no 现查、asset_code、role）；
      · `parent` / `children`：组装关系轻量引用（id/asset_code/material_code_snapshot/
        material_name/status）；
      · `cost_changes` / `reprints`：按 id 降序（最近在前）；
      · `commissioning`：`{segments: [...]}` 调试安装段（**三重判定**：需
        commissioning:read 或 commissioning:report + 设备项目节点读 ACL；不满足时为空数组
        并在 `notes` 说明「无调试查看权限」，不整体报错）；
    - 需要 `warehouse:read` 权限（调试段另按上文判定）。
    """
    return await run_business_tool(
        "asset_get",
        headers=ctx.headers,
        params={"asset_id": asset_id},
        fn=lambda c: _asset_get_impl(c, asset_id=asset_id),
    )
