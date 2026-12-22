"""MCP 往来单位只读工具（PLAN WP5 · 设计 §2.1 / §5.1 / §5.5–§5.7）。

工具：
- ``party_search``：列客户 / 供应商（可按 ``party_type`` 只看一类，或留空看全部），
  每行附地址簿（``party_addresses``）。

契约要点
--------
- **权限**：``party:read``（与 Web ``GET /customers`` / ``GET /suppliers`` 同码）；
  无行级过滤（主数据全量），无码 → ``ToolDenied``（审计 ``denied``）；
- **字段白名单**：``app/mcp/fields.py::FIELDS["customers"]`` / ``["suppliers"]`` /
  ``["party_addresses"]``（显式源列、不 dump ORM）；
- **排序与分页**：``id ASC``（两类混合时再按 ``party_type ASC``，customer 在前）；
  翻页把 ``offset`` 设为上次响应的 ``next_offset``；``total`` = 过滤后条数；
- **脱敏**：不脱敏（设计 §5.7，联系人/电话/地址原文返回；业务不读 ``mcp:plaintext``）。
"""
from __future__ import annotations

from typing import Any

from mcp.server.mcpserver.context import Context
from sqlalchemy import func, literal, or_, select, union_all

from ... import models
from ...helpers import like_contains
from ...permissions import has_permission
from .. import fields as fld
from ..context import (
    McpContext,
    deny,
    page_envelope,
    run_business_tool,
    validate_limit,
    validate_offset,
)

PARTY_READ = "party:read"

#: 输出列（与 FIELDS["customers"] / FIELDS["suppliers"] 一致；模块常量供 union 预选）
_PARTY_COLS = (
    "id", "code", "name", "contact", "phone", "address", "is_active",
    "created_at", "updated_at",
)


def _q_conds(model, pattern: str | None) -> list:
    """关键字条件：编码 / 名称 / 联系人 / 电话（不区分大小写包含匹配；转义 % _ \\）。"""
    if not pattern:
        return []
    return [
        or_(
            model.code.ilike(pattern, escape="\\"),
            model.name.ilike(pattern, escape="\\"),
            model.contact.ilike(pattern, escape="\\"),
            model.phone.ilike(pattern, escape="\\"),
        )
    ]


def _party_select(model, party_type: str):
    return select(
        literal(party_type).label("party_type"),
        *[getattr(model, c).label(c) for c in _PARTY_COLS],
    )


def _party_item(row: Any) -> dict:
    """union 行 → 按 FIELDS 白名单投影（两类同构，键集合与 customers 一致）。"""
    mapping = row._mapping
    out: dict[str, Any] = {"party_type": mapping["party_type"]}
    for name in _PARTY_COLS:
        out[name] = fld.json_safe(mapping[name])
    return out


def _parse_party_type(value: Any) -> str:
    norm = str(value or "").strip().lower()
    if norm not in ("", "customer", "supplier"):
        deny("party_type 仅支持 customer / supplier，留空表示全部")
    return norm


async def _load_addresses(db, rows: list) -> dict[tuple[str, int], list[dict]]:
    """批量装载本页往来单位的地址簿（一次 IN 查询/主体类型；无 N+1）。

    排序与 Web ``GET /party-addresses`` 一致：启用优先 → 默认优先 → id。
    """
    out: dict[tuple[str, int], list[dict]] = {}
    buckets = (
        ("customer", "customer_id", {
            int(r._mapping["id"]) for r in rows if r._mapping["party_type"] == "customer"
        }),
        ("supplier", "supplier_id", {
            int(r._mapping["id"]) for r in rows if r._mapping["party_type"] == "supplier"
        }),
    )
    for ptype, fk_attr, ids in buckets:
        if not ids:
            continue
        col = getattr(models.PartyAddress, fk_attr)
        addrs = (
            await db.execute(
                select(models.PartyAddress)
                .where(col.in_(ids))
                .order_by(
                    models.PartyAddress.is_active.desc(),
                    models.PartyAddress.is_default.desc(),
                    models.PartyAddress.id.asc(),
                )
            )
        ).scalars().all()
        for a in addrs:
            key = (ptype, int(getattr(a, fk_attr)))
            out.setdefault(key, []).append(fld.project(a, fld.FIELDS["party_addresses"]))
    return out


async def _party_search_impl(
    c: McpContext, *, party_type: str, q: str, limit: int, offset: int
) -> dict:
    if not has_permission(c.user, PARTY_READ):
        deny(f"无权限执行该操作（缺少 {PARTY_READ}）")
    limit = validate_limit(limit)
    offset = validate_offset(offset)
    ptype = _parse_party_type(party_type)
    kw = str(q or "").strip()
    pattern = like_contains(kw) if kw else None

    targets: list[tuple[str, Any]] = []
    if ptype in ("", "customer"):
        targets.append(("customer", models.Customer))
    if ptype in ("", "supplier"):
        targets.append(("supplier", models.Supplier))

    selects: list[Any] = []
    total = 0
    for name, model in targets:
        conds = _q_conds(model, pattern)
        selects.append(_party_select(model, name).where(*conds))
        total += int(
            (
                await c.db.execute(
                    select(func.count()).select_from(model).where(*conds)
                )
            ).scalar_one()
        )

    # 显式 Any：mypy 2.4.1 对 union_all(*selects) 的 Unpack 展开会内部崩溃（实测）。
    combined: Any
    if len(selects) > 1:
        combined = union_all(*selects)
    else:
        combined = selects[0]
    pq: Any = combined.subquery()
    rows = (
        await c.db.execute(
            select(pq)
            .order_by(pq.c.id.asc(), pq.c.party_type.asc())
            .limit(limit)
            .offset(offset)
        )
    ).all()

    addresses = await _load_addresses(c.db, rows)
    items = []
    for row in rows:
        item = _party_item(row)
        item["addresses"] = addresses.get((item["party_type"], item["id"]), [])
        items.append(item)
    c.hit_count = total
    return page_envelope(items, total, limit, offset)


async def party_search(
    ctx: Context,
    party_type: str = "",
    q: str = "",
    limit: int = 20,
    offset: int = 0,
) -> dict:
    """查客户/供应商：列出往来单位及其地址簿（联系人、电话、地址、收货地址）。

    - `party_type`：`customer`（客户/甲方）、`supplier`（供应商）、留空 = 两类都返回；
      每行带 `party_type` 区分；两类混合时按 id 升序、同 id 再按 `party_type`（customer 在前）；
    - `q`：匹配编码 / 名称 / 联系人 / 电话（不区分大小写包含匹配）；
    - `limit`：1..100（默认 20）；`offset` ≥ 0；翻页把 `offset` 设为上次响应的 `next_offset`，
      直到 `has_more=false`；
    - 每行附 `addresses`：该主体的地址簿（启用优先 → 默认优先 → id），字段
      id/label/address/contact/phone/is_default/is_active/created_at/updated_at；
    - 含停用行（`is_active=false` 可辨）；业务字段不脱敏；需要 `party:read` 权限（无行级过滤）；
    - 返回 `{items, total, limit, offset, has_more, next_offset}`，`total` 为过滤后条数。
    """
    return await run_business_tool(
        "party_search",
        headers=ctx.headers,
        params={"party_type": party_type, "q": q, "limit": limit, "offset": offset},
        fn=lambda c: _party_search_impl(
            c, party_type=party_type, q=q, limit=limit, offset=offset
        ),
    )
