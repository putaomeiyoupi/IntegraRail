"""MCP 仓库只读工具（PLAN WP6 · 设计 §2.1 / §5.1 / §5.4–§5.6）。

工具：
- ``warehouse_stock``：库存余额（默认只看自有仓且有库存的行；可选附预留行）；
- ``warehouse_doc_search``：五类仓库单据列表（inbound / outbound / transfer / stocktake / assembly）；
- ``warehouse_doc_get``：打开一张单据（单头 + 明细 + 关联移动流水 + 移动链接 + 关联资产）。

契约要点
--------
- **权限**：``warehouse:read``（与 Web 仓库读端点同码）；无行级过滤；无码 → ``ToolDenied``；
- **库存口径**（对齐 Web ``GET /warehouse/stock``）：默认只看自有仓（``owner_type='self'``）且
  ``qty != 0`` 的行；传 ``warehouse_id`` 时按该仓（不再按 owner_type 过滤，同 Web）；
  ``include_non_self=True`` 时含客户仓/供应商仓；``include_reservations=True`` 时每行附
  ``reservations``（``stock_reservations``，按 warehouse+material 匹配）；
- **单据**（对齐 Web 各列表端点）：``status`` 按单据类型校验合法集（非法 → denied）；
  ``q`` 匹配单号与各自附加字段（口径见 ``_DOC_SPECS.q_cols``）；``include_voided`` 默认
  ``false`` 剔除 ``voided_at`` 非空单据（`assembly` 无该列，传入不生效）；排序 ``id ASC``；
- **``warehouse_doc_get`` 返回**：``{doc_type, header, items, movements, movement_links, assets[, scan_assets]}``；
  调拨单（transfer）的关联移动按 ``stock_moves.doc_type='movement' AND doc_id=单 id`` 取，
  ``movement_links`` 为 ``wh_movement_links``（移动单↔业务单据）；盘点单另附 ``scan_assets``
  （``wh_stocktake_assets`` 现场扫码记录）；``assets`` 为 ``wh_doc_assets``；
- **字段白名单**：全部走 ``app/mcp/fields.py::project``，金额/数量 Decimal→float；
  用户外键解析成 ``*_name``（username）。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from mcp.server.mcpserver.context import Context
from sqlalchemy import func, or_, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from ... import inventory_ledger as ledger, models
from ...constants import (
    ASSEMBLY_STATUSES,
    DOC_STATUSES,
    STOCKTAKE_STATUSES,
    TRANSFER_STATUSES,
)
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

DOC_TYPES = ("inbound", "outbound", "transfer", "stocktake", "assembly")


@dataclass(frozen=True)
class _DocSpec:
    """一类仓库单据的元数据（模型 / 字段白名单 / 状态集 / 搜索列 / 关联列）。"""

    model: Any
    fkey: str
    item_model: Any
    item_fkey: str
    statuses: tuple
    has_voided: bool
    q_cols: tuple
    wh_cols: tuple
    user_cols: tuple
    warehouse_both: bool = False
    has_scan_assets: bool = False


_DOC_SPECS: dict[str, _DocSpec] = {
    "inbound": _DocSpec(
        model=models.WhInboundOrder, fkey="wh_inbound_orders",
        item_model=models.WhInboundItem, item_fkey="wh_inbound_items",
        statuses=DOC_STATUSES, has_voided=True,
        q_cols=("order_no", "source_no"),
        wh_cols=("warehouse_id",),
        user_cols=("applicant_id", "posted_by", "created_by"),
    ),
    "outbound": _DocSpec(
        model=models.WhOutboundOrder, fkey="wh_outbound_orders",
        item_model=models.WhOutboundItem, item_fkey="wh_outbound_items",
        statuses=DOC_STATUSES, has_voided=True,
        q_cols=("order_no", "recipient"),
        wh_cols=("warehouse_id",),
        user_cols=("applicant_id", "posted_by", "created_by"),
    ),
    "transfer": _DocSpec(
        model=models.WhTransferOrder, fkey="wh_transfer_orders",
        item_model=models.WhTransferItem, item_fkey="wh_transfer_items",
        statuses=TRANSFER_STATUSES, has_voided=True,
        q_cols=("order_no", "source_no"),
        wh_cols=("from_warehouse_id", "to_warehouse_id"),
        user_cols=("shipped_by", "received_by", "created_by"),
        warehouse_both=True,
    ),
    "stocktake": _DocSpec(
        model=models.WhStocktakeOrder, fkey="wh_stocktake_orders",
        item_model=models.WhStocktakeItem, item_fkey="wh_stocktake_items",
        statuses=STOCKTAKE_STATUSES, has_voided=True,
        q_cols=("order_no", "remark"),
        wh_cols=("warehouse_id",),
        user_cols=("counted_by", "recheck_by", "posted_by", "created_by"),
        has_scan_assets=True,
    ),
    "assembly": _DocSpec(
        model=models.AssemblyOrder, fkey="assembly_orders",
        item_model=models.AssemblyLine, item_fkey="assembly_lines",
        statuses=ASSEMBLY_STATUSES, has_voided=False,
        q_cols=("order_no", "remark"),
        wh_cols=("warehouse_id",),
        user_cols=("posted_by",),
    ),
}


# ---------------------------------------------------------------------------
# 参数校验
# ---------------------------------------------------------------------------
def _require_read(c: McpContext) -> None:
    if not has_permission(c.user, WAREHOUSE_READ):
        deny(f"无权限执行该操作（缺少 {WAREHOUSE_READ}）")


def _opt_id(value: Any, name: str) -> Optional[int]:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        deny(f"{name} 必须是正整数")
    return value


def _parse_doc_type(value: Any) -> tuple[str, _DocSpec]:
    norm = str(value or "").strip().lower()
    spec = _DOC_SPECS.get(norm)
    if spec is None:
        deny("doc_type 仅支持 " + " / ".join(DOC_TYPES))
    return norm, spec


# ---------------------------------------------------------------------------
# 关联装载（批量 IN；无 N+1）
# ---------------------------------------------------------------------------
async def _header_lookups(db: AsyncSession, doc_type: str, spec: _DocSpec, rows: list) -> dict:
    lk: dict[str, Any] = {
        "users": await fld.load_users(
            db, [getattr(r, col) for r in rows for col in spec.user_cols]
        ),
        "warehouses": await fld.load_warehouses(
            db, [getattr(r, col) for r in rows for col in spec.wh_cols]
        ),
    }
    if doc_type == "inbound":
        lk["suppliers"] = await fld.load_suppliers(db, [r.supplier_id for r in rows])
    elif doc_type == "outbound":
        lk["customers"] = await fld.load_customers(db, [r.to_customer_id for r in rows])
        lk["project_nodes"] = await fld.load_project_nodes(db, [r.project_node_id for r in rows])
    elif doc_type == "assembly":
        lk["materials"] = await fld.load_materials(db, [r.product_material_id for r in rows])
    return lk


async def _item_lookups(db: AsyncSession, doc_type: str, rows: list) -> dict:
    lk: dict[str, Any] = {
        "materials": await fld.load_materials(db, [r.material_id for r in rows]),
    }
    if doc_type == "transfer":
        loc_ids = [r.from_location_id for r in rows] + [r.to_location_id for r in rows]
    elif doc_type in ("inbound", "outbound", "stocktake"):
        loc_ids = [r.location_id for r in rows]
    else:
        loc_ids = []
    if loc_ids:
        lk["locations"] = await fld.load_locations(db, loc_ids)
    return lk


# ---------------------------------------------------------------------------
# 库存余额
# ---------------------------------------------------------------------------
def _stock_conds(
    *, warehouse_id: Optional[int], material_id: Optional[int], q: str, include_non_self: bool
) -> list:
    conds: list[Any] = [models.StockBalance.qty != 0]
    if warehouse_id is not None:
        conds.append(models.StockBalance.warehouse_id == warehouse_id)
    elif not include_non_self:
        # 与 Web `_stock_stmt` 同口径：未指定仓时默认只看自有仓；指定仓按该仓
        conds.append(models.Warehouse.owner_type == models.OWNER_SELF)
    if material_id is not None:
        conds.append(models.StockBalance.material_id == material_id)
    kw = str(q or "").strip()
    if kw:
        pat = like_contains(kw)
        conds.append(
            or_(
                models.Material.code.ilike(pat, escape="\\"),
                models.Material.name.ilike(pat, escape="\\"),
                models.Material.spec.ilike(pat, escape="\\"),
            )
        )
    return conds


async def _attach_reservations(db: AsyncSession, rows: list, items: list) -> None:
    """`include_reservations=True` 时给本页每行附 `reservations`（按 warehouse+material 匹配）。"""
    pairs = sorted({(int(r.warehouse_id), int(r.material_id)) for r in rows})
    if not pairs:
        return
    res = (
        await db.execute(
            select(models.StockReservation)
            .where(
                tuple_(
                    models.StockReservation.warehouse_id,
                    models.StockReservation.material_id,
                ).in_(pairs)
            )
            .order_by(models.StockReservation.id.asc())
        )
    ).scalars().all()
    lookups = {
        "warehouses": await fld.load_warehouses(db, [r.warehouse_id for r in res]),
        "materials": await fld.load_materials(db, [r.material_id for r in res]),
        "users": await fld.load_users(db, [r.created_by for r in res]),
    }
    by_pair: dict[tuple[int, int], list[dict]] = {}
    for r in res:
        by_pair.setdefault((int(r.warehouse_id), int(r.material_id)), []).append(
            fld.project(r, fld.FIELDS["stock_reservations"], lookups)
        )
    for row, item in zip(rows, items):
        item["reservations"] = by_pair.get((int(row.warehouse_id), int(row.material_id)), [])


async def _warehouse_stock_impl(
    c: McpContext,
    *,
    warehouse_id: Optional[int],
    material_id: Optional[int],
    q: str,
    include_non_self: bool,
    include_reservations: bool,
    limit: int,
    offset: int,
) -> dict:
    _require_read(c)
    limit = validate_limit(limit)
    offset = validate_offset(offset)
    wid = _opt_id(warehouse_id, "warehouse_id")
    mid = _opt_id(material_id, "material_id")
    conds = _stock_conds(
        warehouse_id=wid, material_id=mid, q=q, include_non_self=bool(include_non_self),
    )
    # B5-24 方案 C′：一物一码真源是 inventory_assets（不进数量余额）⇒ 余额查询排除 serial，
    # 由 `inventory_ledger.serial_stock_rows` 派生后合并（与 Web `/warehouse/stock` 同口径）。
    conds.append(or_(models.Material.tracking_mode.is_(None),
                     models.Material.tracking_mode != "serial"))

    base = (
        select(models.StockBalance)
        .join(models.Warehouse, models.Warehouse.id == models.StockBalance.warehouse_id)
        .join(models.Material, models.Material.id == models.StockBalance.material_id)
    )
    bal_rows = list(
        (await c.db.execute(base.where(*conds).order_by(models.StockBalance.id.asc())))
        .scalars().all()
    )
    serial_rows = await ledger.serial_stock_rows(
        c.db, warehouse_id=wid, material_id=mid, q=q,
        include_external=bool(include_non_self),
    )
    merged: list[Any] = list(bal_rows) + [
        ledger.DerivedBalance(
            id=0, warehouse_id=r["warehouse_id"], location_id=r["location_id"],
            material_id=r["material_id"], qty=r["qty"], amount=r["amount"],
            updated_at=r["updated_at"],
        )
        for r in serial_rows
    ]
    total = len(merged)
    rows = merged[offset: offset + limit]
    lookups = {
        "warehouses": await fld.load_warehouses(c.db, [r.warehouse_id for r in rows]),
        "locations": await fld.load_locations(c.db, [r.location_id for r in rows]),
        "materials": await fld.load_materials(c.db, [r.material_id for r in rows]),
    }
    items = [fld.project(r, fld.FIELDS["stock_balances"], lookups) for r in rows]
    if include_reservations:
        await _attach_reservations(c.db, rows, items)
    c.hit_count = total
    return page_envelope(items, total, limit, offset)


# ---------------------------------------------------------------------------
# 单据搜索 / 详情
# ---------------------------------------------------------------------------
def _doc_conds(
    spec: _DocSpec,
    *,
    warehouse_id: Optional[int],
    status: str,
    q: str,
    include_voided: bool,
) -> list:
    conds: list[Any] = []
    if status:
        conds.append(spec.model.status == status)
    if warehouse_id is not None:
        if spec.warehouse_both:
            conds.append(
                or_(
                    spec.model.from_warehouse_id == warehouse_id,
                    spec.model.to_warehouse_id == warehouse_id,
                )
            )
        else:
            conds.append(spec.model.warehouse_id == warehouse_id)
    if not include_voided and spec.has_voided and status != "void":
        # 作废行默认剔除；显式 `status="void"` 时视为要看作废单（否则恒空，属自相矛盾）
        conds.append(spec.model.voided_at.is_(None))
    kw = str(q or "").strip()
    if kw:
        pat = like_contains(kw)
        conds.append(
            or_(*[getattr(spec.model, col).ilike(pat, escape="\\") for col in spec.q_cols])
        )
    return conds


async def _warehouse_doc_search_impl(
    c: McpContext,
    *,
    doc_type: str,
    warehouse_id: Optional[int],
    status: str,
    q: str,
    include_voided: bool,
    limit: int,
    offset: int,
) -> dict:
    _require_read(c)
    limit = validate_limit(limit)
    offset = validate_offset(offset)
    norm, spec = _parse_doc_type(doc_type)
    wid = _opt_id(warehouse_id, "warehouse_id")
    st = str(status or "").strip()
    if st and st not in spec.statuses:
        deny(f"{norm} 单据 status 仅支持 " + " / ".join(spec.statuses))
    conds = _doc_conds(
        spec, warehouse_id=wid, status=st, q=q, include_voided=bool(include_voided),
    )

    total = int(
        (
            await c.db.execute(select(func.count()).select_from(spec.model).where(*conds))
        ).scalar_one()
    )
    rows = (
        await c.db.execute(
            select(spec.model)
            .where(*conds)
            .order_by(spec.model.id.asc())
            .limit(limit)
            .offset(offset)
        )
    ).scalars().all()
    lookups = await _header_lookups(c.db, norm, spec, rows)
    items = [fld.project(r, fld.FIELDS[spec.fkey], lookups) for r in rows]
    c.hit_count = total
    return page_envelope(items, total, limit, offset)


async def _warehouse_doc_get_impl(c: McpContext, *, doc_type: str, doc_id: int) -> dict:
    _require_read(c)
    norm, spec = _parse_doc_type(doc_type)
    if isinstance(doc_id, bool) or not isinstance(doc_id, int) or doc_id <= 0:
        deny("doc_id 必须是正整数")
    doc = await c.db.get(spec.model, doc_id)
    if doc is None:
        not_found_or_denied()
    c.target_id = int(doc.id)
    db = c.db

    header_lk = await _header_lookups(db, norm, spec, [doc])
    header = fld.project(doc, fld.FIELDS[spec.fkey], header_lk)

    order_cols = (
        (spec.item_model.row_no.asc(), spec.item_model.id.asc())
        if hasattr(spec.item_model, "row_no")
        else (spec.item_model.id.asc(),)
    )
    item_rows = (
        await db.execute(
            select(spec.item_model)
            .where(spec.item_model.order_id == doc_id)
            .order_by(*order_cols)
        )
    ).scalars().all()
    item_lk = await _item_lookups(db, norm, item_rows)
    items = [fld.project(r, fld.FIELDS[spec.item_fkey], item_lk) for r in item_rows]

    # 关联移动流水：调拨单的流水 doc_type='movement'（doc_id=移动单 id）；其余同名
    move_doc_type = "movement" if norm == "transfer" else norm
    move_rows = (
        await db.execute(
            select(models.StockMove)
            .where(models.StockMove.doc_type == move_doc_type, models.StockMove.doc_id == doc_id)
            .order_by(models.StockMove.id.asc())
        )
    ).scalars().all()
    move_lk = {
        "warehouses": await fld.load_warehouses(db, [m.warehouse_id for m in move_rows]),
        "locations": await fld.load_locations(db, [m.location_id for m in move_rows]),
        "materials": await fld.load_materials(db, [m.material_id for m in move_rows]),
        "users": await fld.load_users(db, [m.operator_id for m in move_rows]),
    }
    movements = [fld.project(m, fld.FIELDS["stock_moves"], move_lk) for m in move_rows]

    link_rows = []
    if norm == "transfer":
        link_rows = (
            await db.execute(
                select(models.WhMovementLink)
                .where(models.WhMovementLink.movement_id == doc_id)
                .order_by(models.WhMovementLink.id.asc())
            )
        ).scalars().all()
    movement_links = [fld.project(r, fld.FIELDS["wh_movement_links"]) for r in link_rows]

    asset_links = (
        await db.execute(
            select(models.WhDocAsset)
            .where(models.WhDocAsset.doc_type == norm, models.WhDocAsset.doc_id == doc_id)
            .order_by(models.WhDocAsset.id.asc())
        )
    ).scalars().all()
    asset_lk = {"assets": await fld.load_assets(db, [l.asset_id for l in asset_links])}
    assets = [fld.project(l, fld.FIELDS["wh_doc_assets"], asset_lk) for l in asset_links]

    out: dict[str, Any] = {
        "doc_type": norm,
        "header": header,
        "items": items,
        "movements": movements,
        "movement_links": movement_links,
        "assets": assets,
    }
    if spec.has_scan_assets:
        scan_rows = (
            await db.execute(
                select(models.WhStocktakeAsset)
                .where(models.WhStocktakeAsset.order_id == doc_id)
                .order_by(models.WhStocktakeAsset.id.asc())
            )
        ).scalars().all()
        scan_lk = {
            "assets": await fld.load_assets(db, [r.asset_id for r in scan_rows]),
            "locations": await fld.load_locations(db, [r.scanned_location_id for r in scan_rows]),
            "users": await fld.load_users(db, [r.scanned_by for r in scan_rows]),
        }
        out["scan_assets"] = [
            fld.project(r, fld.FIELDS["wh_stocktake_assets"], scan_lk) for r in scan_rows
        ]
    c.hit_count = len(items) + len(movements) + len(assets)
    return out


# ---------------------------------------------------------------------------
# 工具入口（SDK 注入 ctx: Context；注册在 app/mcp/tools/__init__.py）
# ---------------------------------------------------------------------------
async def warehouse_stock(
    ctx: Context,
    warehouse_id: Optional[int] = None,
    material_id: Optional[int] = None,
    q: str = "",
    include_non_self: bool = False,
    include_reservations: bool = False,
    limit: int = 20,
    offset: int = 0,
) -> dict:
    """现在有多少：查库存余额与金额（默认只看自有仓有库存的行，可附预留）。

    - `warehouse_id`：指定仓库（不给时默认只看**自有仓** `owner_type='self'`；给了则按该仓，
      不再按 owner_type 过滤——与 Web 库存页同口径）；
    - `material_id`：只看某物资；`q`：匹配物资编码 / 名称 / 规格（包含匹配）；
    - `include_non_self`：默认 false；true 时含客户仓/供应商仓（仅未指定 `warehouse_id` 时生效）；
    - `include_reservations`：默认 false；true 时每行附 `reservations`（`stock_reservations`
      按该仓+该物资匹配，含 qty/status/created_by_name 等）；
    - 只返回 `qty != 0` 的行；按 id 升序；`limit` 1..100（默认 20），`offset` ≥ 0；
    - 返回 `{items, total, limit, offset, has_more, next_offset}`；每行含
      warehouse_* / location_* / material_* / qty / amount / avg_cost / tracking_mode / updated_at
      （及 owner_type / owner_name / is_virtual 口径标注）；
    - 需要 `warehouse:read` 权限。
    """
    return await run_business_tool(
        "warehouse_stock",
        headers=ctx.headers,
        params={
            "warehouse_id": warehouse_id, "material_id": material_id, "q": q,
            "include_non_self": include_non_self,
            "include_reservations": include_reservations,
            "limit": limit, "offset": offset,
        },
        fn=lambda c: _warehouse_stock_impl(
            c, warehouse_id=warehouse_id, material_id=material_id, q=q,
            include_non_self=include_non_self, include_reservations=include_reservations,
            limit=limit, offset=offset,
        ),
    )


async def warehouse_doc_search(
    ctx: Context,
    doc_type: str,
    warehouse_id: Optional[int] = None,
    status: str = "",
    q: str = "",
    include_voided: bool = False,
    limit: int = 20,
    offset: int = 0,
) -> dict:
    """找仓库单据：列出入库 / 出库 / 调拨 / 盘点 / 组装单（单头摘要）。

    - `doc_type`：必填，`inbound` / `outbound` / `transfer` / `stocktake` / `assembly`；
    - `warehouse_id`：按仓过滤（调拨单匹配调出仓**或**调入仓）；
    - `status`：单据状态，空 = 全部；合法值随 `doc_type` 不同（非法 → 报错）：
      · inbound / outbound：draft / posted / void；
      · transfer：draft / posted / shipped / received / void；
      · stocktake：draft / counting / recheck / posted / void；
      · assembly：draft / posted；
    - `q`：匹配单号与各自附加字段（入库=来源单号；出库=收货人；调拨=来源单号；
      盘点/组装=备注）；
    - `include_voided`：默认 false，剔除 `voided_at` 非空的单据；显式传 `status="void"` 时
      视为要看作废单（无需再传 `include_voided`）；`assembly` 无作废态（无该列，传 true 不生效）；
    - `limit` 1..100（默认 20），`offset` ≥ 0，按 id 升序；返回 `{items, total, limit, offset,
      has_more, next_offset}`；需要 `warehouse:read` 权限。
    """
    return await run_business_tool(
        "warehouse_doc_search",
        headers=ctx.headers,
        params={
            "doc_type": doc_type, "warehouse_id": warehouse_id, "status": status,
            "q": q, "include_voided": include_voided, "limit": limit, "offset": offset,
        },
        fn=lambda c: _warehouse_doc_search_impl(
            c, doc_type=doc_type, warehouse_id=warehouse_id, status=status, q=q,
            include_voided=include_voided, limit=limit, offset=offset,
        ),
    )


async def warehouse_doc_get(ctx: Context, doc_type: str, doc_id: int) -> dict:
    """打开一张仓库单据：单头 + 明细 + 关联移动流水 + 移动链接 + 关联资产。

    - `doc_type`：`inbound` / `outbound` / `transfer` / `stocktake` / `assembly`；`doc_id`：单据 id；
      不存在与无权访问同一报错「不存在或无权访问」；
    - 返回 `{doc_type, header, items, movements, movement_links, assets[, scan_assets]}`：
      · `header`：`<doc_type>_orders` 白名单投影（含 warehouse_name、申请人/过账人等）；
      · `items`：明细（`<doc_type>_items` / `assembly_lines`，带 material_code/name/spec/unit）；
      · `movements`：`stock_moves` 行（`doc_type`/`doc_id` 对应本单；调拨单对应
        `doc_type='movement'`），含 biz_type/qty_delta/amount_delta/balance_* 等；
      · `movement_links`：`wh_movement_links`（仅调拨单有；移动单↔业务单据来源）；
      · `assets`：`wh_doc_assets`（本单关联的实物码，带 asset_code / role）；
      · `scan_assets`：仅 `stocktake`，`wh_stocktake_assets` 现场扫码记录；
    - 需要 `warehouse:read` 权限。
    """
    return await run_business_tool(
        "warehouse_doc_get",
        headers=ctx.headers,
        params={"doc_type": doc_type, "doc_id": doc_id},
        fn=lambda c: _warehouse_doc_get_impl(c, doc_type=doc_type, doc_id=doc_id),
    )
