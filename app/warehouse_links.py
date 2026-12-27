"""仓库单据 ←→ 业务单据的联动（0108「双单强制一对一」）。

规则
----
一张业务单据（采购到货 / 供货到货 / 移交）**最多生成一张未作废的仓库单据**；
仓库单据用 `source_type + source_id` 指回业务单据，`source_no` 只是展示快照。

为什么独立成模块，而不是写在某个路由里
------------------------------------
1. 采购、供货、仓库三个路由都要用（生成时要查重、作废时要拦），
   放在任一 `routers/*.py` 里都会造成 router → router 的横向依赖；
2. **「哪些状态算活着」必须只有一处定义** —— 否则「生成」按一套判、`作废`按另一套判，
   就会出现「作废了却仍拦住重新生成」或反过来「重复生成两张单」。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Optional, Tuple

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from . import models
from .constants import DOC_DRAFT, DOC_VOID, TRANSFER_DRAFT, TRANSFER_VOID, WAREHOUSE_STATUS_ZH

# source_type 取值（业务侧）。落库为 VARCHAR(30)，这几个常量是唯一真源。
SOURCE_PURCHASE_ARRIVAL = "purchase_arrival"   # 采购到货 → 移动单
SOURCE_SUPPLY_ARRIVAL = "supply_arrival"       # 供货到货 → 移动单
SOURCE_TRANSFER_RECORD = "transfer_record"     # 移交 → 移动单

# 业务单据联动「一步自动过账」白名单（WP4-A / H5 / D1）：
# 这些入口的闸门是各自合同域的写码（purchase:write / supply:write），
# **不要求 warehouse:post**，因为业务事实即库存事实；作废/冲销仍要 warehouse:post。
# 新增自动过账来源必须同时更新契约 docs/contracts/rbac-acl.md 与
# tests/api/test_auto_post_whitelist.py。SOURCE_SUPPLY_ARRIVAL 已停用不在此列。
AUTO_POST_SOURCES = frozenset({SOURCE_PURCHASE_ARRIVAL, SOURCE_TRANSFER_RECORD})

# 展示用中文（错误提示里要说人话；资产详情也复用这一份，勿在别处再写一张表）
_DOC_LABELS = {
    "inbound": "入库单",
    "outbound": "出库单",
    "transfer": "调拨单",
    # 下面三项 2026-12-13 补：资产详情要按 doc_type 显示来源单据，
    # 缺键会统一落到「仓库单据」（不算错，但等于没告诉用户是哪张单）。
    "movement": "移动单",
    "assembly": "组装单",
    "stocktake": "盘点单",
    "transfer_record": "供货移交单",
    "supply_arrival": "供货到货单",  # B5-33
}
# 真源 = app/constants.py（R-0333）；单据与调拨共用一套中文。
_STATUS_LABELS = WAREHOUSE_STATUS_ZH


def status_label(status: str) -> str:
    return _STATUS_LABELS.get(status, status)


async def find_live_doc(
    db: AsyncSession, source_type: str, source_id: int
) -> Optional[Tuple[str, Any]]:
    """找该业务单据生成的**未作废**仓库单据，返回 (类别, 单据对象) 或 None。

    ⚠️ R-0320：返回类型原写 `Tuple[str, object]` —— mypy 于是把单据当 object，
    调用方访问 `.order_no` / `.status` / `.voided_at` 全部报 attr-defined。
    单据可能是入库单/出库单/移动单三种之一，静态无法收窄 ⇒ 用 Any（运行时由 kind 区分）。

    ⚠️ 「未作废」是幂等与作废守卫的共同口径：
       - 幂等：已有活单据 → 直接返回它，不重复生成；
       - 作废守卫：有活单据 → 拒绝作废源单，先作废仓库单据。
       作废后的单据**不占位**（部分唯一索引 `status <> 'void'` 同口径）。
    """
    # v4：`wh_transfer_orders` 已升级为统一移动单，采购/供货到货与移交都自动过账并挂
    # `wh_movement_links`，不再有「草稿仓库单据」这一层。本函数只服务旧的入/出库单。
    for kind, model in (
        ("inbound", models.WhInboundOrder),
        ("outbound", models.WhOutboundOrder),
    ):
        row = await db.scalar(
            select(model)
            .where(model.source_type == source_type,
                   model.source_id == source_id,
                   model.status != TRANSFER_VOID)
            .order_by(model.id.desc())
            .limit(1)
        )
        if row is not None:
            return kind, row
    return None


async def assert_no_live_doc(
    db: AsyncSession, source_type: str, source_id: int, *, action: str = "作废"
) -> None:
    """作废源单前的硬约束：存在未作废的「草稿/未过账」联动仓库单据就拒绝。

    v4：仓库单据统一为移动单，关联真源是 ``wh_movement_links``；旧入/出库单只剩
    历史存量。若只查旧表，守卫从 v4 起恒放行、形同虚设，故这里**经链接表查移动单**。
    ⚠️ H2（合同作废默认不冲销库存）：已过账（posted / shipped / received）的移动单
    **一律放行** —— 放行只表示「不阻止业务单据作废」，**不等于会冲销库存**；
    不得仅因存在 posted 链接就阻止业务单据作废；这里只拦「草稿 / 未过账」的
    联动单据。是否生成反向流水由调用方按显式 ``reverse_stock=true`` 且具备
    ``warehouse:post`` 决定（``void_movement_of_source``）；默认 ``reverse_stock=false``
    时放行但不冲销，库存与流水保持原状、业务单据照样作废。
    """
    # ① 旧单据（历史存量兼容：v3 遗留的入/出库单，不在 v4 移动单链接链上）
    hit = await find_live_doc(db, source_type, source_id)
    if hit is not None:
        kind, doc = hit
        label = _DOC_LABELS[kind]
        raise HTTPException(
            400,
            f"该单据已生成{label} {doc.order_no}（{status_label(doc.status)}）："
            f"请先在「仓库管理」中作废{label}，再{action}本单",
        )
    # ② v4 移动单（wh_movement_links 为真源）：只拦草稿 / 未过账的联动单据，
    #    已过账（posted / shipped / received）一律放行 —— H2 默认作废不冲销库存。
    rows = (await db.execute(
        select(models.WhTransferOrder.order_no)
        .join(models.WhMovementLink,
              models.WhMovementLink.movement_id == models.WhTransferOrder.id)
        .where(
            models.WhMovementLink.source_type == source_type,
            models.WhMovementLink.source_id == int(source_id),
            models.WhTransferOrder.status == TRANSFER_DRAFT,
        )
    )).all()
    if rows:
        raise HTTPException(
            400,
            f"该单据已关联未过账的草稿移动单 {rows[0][0]}："
            f"请先在「仓库管理」中作废该草稿单，再{action}本单",
        )
    # 已过账移动单放行：只表示不阻止业务单据作废，不必然伴随冲销。
    # 默认 reverse_stock=false（或调用方无 warehouse:post）时放行但不冲销，
    # 库存与流水保持原状；仅显式请求且具备权限时才由 void_movement_of_source 生成反向流水。


def doc_label(kind: str) -> str:
    return _DOC_LABELS.get(kind, "仓库单据")


async def live_doc_map(
    db: AsyncSession, source_type: str, source_ids
) -> dict:
    """批量取 `source_id → (order_no, status)`（列表页展示用，避免 N+1）。

    **数据源是移动单**（`wh_transfer_orders`），不是入库单/出库单。
    v4 起采购到货 / 供货到货 / 移交三类合同流程一律只生成移动单并挂
    `wh_movement_links`，`wh_inbound_orders` / `wh_outbound_orders` 只剩手工录入在用。
    此前这里按 `_TABLES_BY_SOURCE` 查那两张表 ⇒ 合同页的「仓库单号」列恒为「—」，
    用户会误以为仓库单没生成（其实早已过账）。现统一经链接表查移动单，
    前端据此跳「仓库管理 → 调拨」详情。

    只返回**未作废**的移动单（`uq_wml_source` 保证一源单一链接）；
    值 = `(id, order_no, status)`：id 供前端「点单号跳转到那张单」用。
    """
    ids = [int(i) for i in source_ids if i]
    if not ids:
        return {}
    rows = (await db.execute(
        select(
            models.WhMovementLink.source_id,
            models.WhTransferOrder.id,
            models.WhTransferOrder.order_no,
            models.WhTransferOrder.status,
        )
        .join(
            models.WhTransferOrder,
            models.WhTransferOrder.id == models.WhMovementLink.movement_id,
        )
        .where(
            models.WhMovementLink.source_type == source_type,
            models.WhMovementLink.source_id.in_(ids),
            models.WhTransferOrder.status != TRANSFER_VOID,
        )
        .order_by(models.WhMovementLink.id.desc())
    )).all()
    out: dict = {}
    for sid, doc_id, no, status in rows:
        out.setdefault(int(sid), (int(doc_id), no, status))
    return out


async def fill_live_docs(db: AsyncSession, rows, source_type: str) -> None:
    """给 Pydantic 行回填 `wh_doc_no` / `wh_doc_status`（未生成则 None）。"""
    if not rows:
        return
    mp = await live_doc_map(db, source_type, (getattr(r, "id", None) for r in rows))
    for r in rows:
        rid = getattr(r, "id", None)
        hit = mp.get(int(rid)) if rid else None
        r.wh_doc_id = hit[0] if hit else None
        r.wh_doc_no = hit[1] if hit else None
        r.wh_doc_status = hit[2] if hit else None


async def void_draft_live_doc(
    db: AsyncSession,
    source_type: str,
    source_id: int,
    *,
    reason: Optional[str] = None,
) -> Optional[str]:
    """源单作废 / 删除时，**自动作废**它生成的草稿仓库单据；已过账（在途）的不动。

    为什么要自动清草稿
    ------------------
    草稿单没有任何库存影响，而且它是**系统在保存时自动创建的** —— 用户从没做过
    「建这张单」的决定，不该被要求先跑去仓库页处理一张自己没建过的单。
    一旦过账（库存 / 成本已写）就必须人工冲销：自动作废会掩盖真实业务动作，
    所以这里只处理 `status == 'draft'`，其余仍由调用方的 `assert_no_live_doc` 拦住。

    返回被作废的单据类别（`inbound` / `outbound` / `transfer`），未处理则为 None。
    """
    hit = await find_live_doc(db, source_type, source_id)
    if hit is None:
        return None
    kind, doc = hit
    if getattr(doc, "status", None) != DOC_DRAFT:
        return None
    # `doc` 是多态的（inbound / outbound / transfer 任一），三族的 void 值一致，
    # 取 `DOC_VOID` 作代表；判据见 docs/contracts/schema-sync.md「单据状态族」。
    doc.status = DOC_VOID
    doc.voided_at = datetime.now(timezone.utc)
    if hasattr(doc, "void_reason"):
        doc.void_reason = (reason or "源单作废，草稿仓库单据自动作废")[:500]
    return kind
