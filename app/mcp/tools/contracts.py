"""MCP 合同域只读工具（PLAN WP3 · 设计 §5.1–§5.3 / §5.5–§5.6 / §7）。

工具：
- ``contract_list``：列出当前令牌账号**有权查看**的供货 / 采购合同（GRANT-only 也可见，
  不要求全局 ``supply:read`` / ``purchase:read``，与 Web 列表端点同口径）；
- ``contract_get``：打开一份合同 → 合同头 + 按需展开各关联节（每节独立分页；
  缺省或 ``all`` 时附 ``summary`` 各节计数）。

契约要点
--------
- **可见性**：一律 ``load_contract_perms`` + ``contract_is_visible``（``(全局 ∪ grant) − deny``，
  super-admin 直通）。目标不可见与不存在**同一文案**「不存在或无权访问」（``ToolDenied`` = denied）；
- **分页**：列表 ``limit`` 1..100 默认 20、``offset ≥ 0``，按 ``id ASC``；**先过滤（SQL q/status +
  内存 ACL）再切片**，``total`` = 权限过滤后的条数；
- **参数校验**（非法 ``contract_type`` / 非法 ``status`` / 非法节名 / ``limit`` 或
  ``section_limit`` 越界 / ``offset`` 为负）→ ``ToolDenied``（审计 ``outcome=denied``）；
- **作废 / 软删**：默认剔除（``voided_at`` 非空、明细 ``deleted_at`` 非空）；``include_voided=True``
  时包含含 ``voided_at`` 的行（pricing / receipts / shipments / arrivals / transfers /
  conversions，及供货 arrivals 所在发货单的作废态）；明细软删永不返回；
- **字段白名单**：全部走 ``app/mcp/fields.py::project``（显式列，不 dump ORM 对象）；
  金额/数量 Decimal→float、日期 datetime→ISO（对齐现有 schemas 序列化口径，不在工具层另写转换）；
- **字段命名**：用户外键一律解析成 ``*_name``；业务对象 id 保留（如 ``item_id`` / ``pricing_apply_id``）；
- **复合节**（设计 §2.1 映射里「A + B + 关联 C」）：
  - ``pricing``：``items`` = 计价申请行，每行内嵌 ``deductions``（本笔抵扣明细）与
    ``lump_deductions``（本笔被核销明细）；节信封额外带 ``rounding_adjustments``（合同级尾差补差）；
  - ``receipts``：``items`` = 收款/付款行，每行内嵌 ``shares``（分摊明细）与 ``payment_matches``
    （关联资金匹配）；节信封额外带 ``amount_events``（本合同明细的金额变动流水）；
  - 这两个额外键是**合同级/节级附加数据**，不参与 ``items`` 分页；``items`` 的分页语义不变。
- **跨节不串数据**：每节查询都以本合同为界（``contract_id`` / 经明细 join 限定）。
- 各节构建器 / 计数 / 解析在 ``contract_sections.py``（控单文件 800 行门禁）。
"""
from __future__ import annotations

from typing import Any

from mcp.server.mcpserver.context import Context
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from ... import models
from ...contract_acl import ContractType, contract_is_visible, load_contract_perms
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
from .contract_sections import (
    PURCHASE_SECTIONS,
    SECTIONS_BY_TYPE,
    SUPPLY_SECTIONS,
    _SECTION_BUILDERS,
    _count_section,
    _parse_contract_type,
    _parse_sections,
    _sec_receipts,
    _validate_status,
)

__all__ = [
    "PURCHASE_SECTIONS",
    "SECTIONS_BY_TYPE",
    "SUPPLY_SECTIONS",
    "contract_get",
    "contract_list",
]


# ---------------------------------------------------------------------------
# 批量名称解析
# ---------------------------------------------------------------------------
async def _contract_lookups(db: AsyncSession, rows: list, ctype: ContractType) -> dict:
    lookups: dict[str, Any] = {
        "users": await fld.load_users(db, [r.created_by for r in rows]),
    }
    if ctype is ContractType.SUPPLY:
        lookups["customers"] = await fld.load_customers(db, [r.customer_id for r in rows])
    else:
        lookups["suppliers"] = await fld.load_suppliers(db, [r.supplier_id for r in rows])
    return lookups


# ---------------------------------------------------------------------------
# 实现函数
# ---------------------------------------------------------------------------
async def _contract_list(
    c: McpContext, *, contract_type: str, q: str, status: str, limit: int, offset: int
) -> dict:
    ctype = _parse_contract_type(contract_type)
    st = _validate_status(status)
    limit = validate_limit(limit)
    offset = validate_offset(offset)
    kw = (q or "").strip()

    model: Any
    party_model: Any
    if ctype is ContractType.SUPPLY:
        model, party_model, party_fk = models.SupplyContract, models.Customer, models.SupplyContract.customer_id
        fkey = "supply_contracts"
    else:
        model, party_model, party_fk = models.PurchaseContract, models.Supplier, models.PurchaseContract.supplier_id
        fkey = "purchase_contracts"

    stmt = select(model)
    if st:
        stmt = stmt.where(model.status == st)
    if kw:
        pat = like_contains(kw)
        stmt = stmt.join(party_model, party_model.id == party_fk).where(
            or_(
                model.contract_no.ilike(pat, escape="\\"),
                model.external_no.ilike(pat, escape="\\"),
                party_model.name.ilike(pat, escape="\\"),
            )
        )
    stmt = stmt.order_by(model.id.asc())
    rows = (await c.db.execute(stmt)).scalars().all()

    perms = await load_contract_perms(c.db, c.user.id)
    is_super = has_permission(c.user, ADMIN_CODE)
    visible = [
        r for r in rows
        if contract_is_visible(c.user.permissions or [], perms, ctype, r.id, is_super_admin=is_super)
    ]
    total = len(visible)
    page = visible[offset: offset + limit]
    lookups = await _contract_lookups(c.db, page, ctype)
    items = [fld.project(r, fld.FIELDS[fkey], lookups) for r in page]
    c.hit_count = total
    return page_envelope(items, total, limit, offset)


async def _contract_get(
    c: McpContext, *, contract_type: str, contract_id: int, sections: str,
    section_limit: int, section_offset: int, include_voided: bool = False,
) -> dict:
    ctype = _parse_contract_type(contract_type)
    if isinstance(contract_id, bool) or not isinstance(contract_id, int) or contract_id <= 0:
        deny("contract_id 必须是正整数")
    limit = validate_limit(section_limit, name="section_limit")
    offset = validate_offset(section_offset, name="section_offset")
    names, include_summary = _parse_sections(sections, ctype)

    model = models.SupplyContract if ctype is ContractType.SUPPLY else models.PurchaseContract
    contract = await c.db.get(model, contract_id)
    if contract is None:
        not_found_or_denied()
    perms = await load_contract_perms(c.db, c.user.id)
    if not contract_is_visible(
        c.user.permissions or [], perms, ctype, contract.id,
        is_super_admin=has_permission(c.user, ADMIN_CODE),
    ):
        not_found_or_denied()

    c.target_id = int(contract.id)
    fkey = "supply_contracts" if ctype is ContractType.SUPPLY else "purchase_contracts"
    is_super = has_permission(c.user, ADMIN_CODE)
    header = fld.project(contract, fld.FIELDS[fkey], await _contract_lookups(c.db, [contract], ctype))

    out: dict[str, Any] = {"contract": header, "sections": {}}
    if include_summary:
        out["summary"] = {
            name: await _count_section(
                c.db, contract, ctype, name, include_voided=include_voided
            )
            for name in SECTIONS_BY_TYPE[ctype.value]
        }
    total_items = 0
    for name in names:
        if name == "receipts":
            env = await _sec_receipts(
                c.db, contract, ctype, limit, offset,
                user=c.user, perms=perms, is_super=is_super, include_voided=include_voided,
            )
        else:
            env = await _SECTION_BUILDERS[name](
                c.db, contract, ctype, limit, offset, include_voided=include_voided
            )
        out["sections"][name] = env
        total_items += len(env["items"])
    c.hit_count = total_items
    return out


# ---------------------------------------------------------------------------
# 工具入口（SDK 注入 ctx: Context；注册在 app/mcp/tools/__init__.py）
# ---------------------------------------------------------------------------
async def contract_list(
    ctx: Context,
    contract_type: str,
    q: str = "",
    status: str = "",
    limit: int = 20,
    offset: int = 0,
) -> dict:
    """找合同：列出当前令牌账号有权查看的供货/采购合同（编号、对方、日期、状态、金额）。

    - `contract_type`：`supply`（供货）或 `purchase`（采购），必填；
    - `q`：匹配合同编号 / 外部编号 / 对方名称（包含匹配，同 Web 列表口径）；
    - `status`：`draft` / `active` / `completed` / `closed`，空 = 全部；
    - `limit`：1..100（默认 20）；`offset` ≥ 0；按 id 升序，翻页把 `offset` 设为上次返回的
      `next_offset`，直到 `has_more=false`；
    - 可见性与 Web 同源（合同级 effective 权限，仅被 GRANT 的合同也可见；被 DENY 的不出现）。
    - 返回 `{items, total, limit, offset, has_more, next_offset}`，`total` 为过滤后条数。
    """
    return await run_business_tool(
        "contract_list",
        headers=ctx.headers,
        params={
            "contract_type": contract_type, "q": q, "status": status,
            "limit": limit, "offset": offset,
        },
        fn=lambda c: _contract_list(
            c, contract_type=contract_type, q=q, status=status, limit=limit, offset=offset,
        ),
    )


async def contract_get(
    ctx: Context,
    contract_type: str,
    contract_id: int,
    sections: str = "",
    section_limit: int = 20,
    section_offset: int = 0,
    include_voided: bool = False,
) -> dict:
    """打开一份合同：返回合同头 + 所选关联节的分页列表（每节独立信封）。

    - `contract_type`：`supply` 或 `purchase`；`contract_id`：合同 id；
    - `sections`：逗号分隔的节名；**缺省 = `items`**；`all` = 全部节；
      供货合法节：items, adjustments, pricing, receipts, shipments, arrivals, transfers,
      conversions, categories；
      采购合法节：items, adjustments, pricing, receipts, shipments, arrivals, signoffs；
      非法节名会报错并列出合法节；
    - 缺省或 `all` 时返回 `summary`（各节条数，供先看规模再决定展开哪节）；
      显式指定节时不返回 `summary`；
    - `section_limit`：1..100（默认 20）；`section_offset` ≥ 0；翻页把 `section_offset` 设为
      该节返回的 `next_offset`，直到 `has_more=false`；多节共用同一 offset（各取该 offset 页）；
    - 每节信封：`{items, total, limit, offset, has_more, next_offset}`；其中：
      · `pricing` 每行内嵌 `deductions` / `lump_deductions`，节信封另带 `rounding_adjustments`；
      · `receipts` 每行内嵌 `shares` / `payment_matches`，节信封另带 `amount_events`；
    - `include_voided`：默认 `false` 剔除作废行（`voided_at` 非空）；传 `true` 时包含作废行
      （覆盖 pricing / receipts / shipments / arrivals / transfers / conversions；明细软删仍不返回）；
    - 不可见合同与不存在同一报错「不存在或无权访问」。
    """
    return await run_business_tool(
        "contract_get",
        headers=ctx.headers,
        params={
            "contract_type": contract_type, "contract_id": contract_id,
            "sections": sections, "section_limit": section_limit,
            "section_offset": section_offset, "include_voided": include_voided,
        },
        fn=lambda c: _contract_get(
            c, contract_type=contract_type, contract_id=contract_id, sections=sections,
            section_limit=section_limit, section_offset=section_offset,
            include_voided=bool(include_voided),
        ),
    )
