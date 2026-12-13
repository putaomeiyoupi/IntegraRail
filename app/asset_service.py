# -*- coding: utf-8 -*-
"""一物一码建码服务（R-0291 P2）。

**唯一建码入口** `allocate_assets_for_inbound()`：采购到货、手工入库、BOM 产出都走它。

为什么不能只在 `post_inbound` 里建码
------------------------------------
采购到货**不经过** `WhInboundOrder`：它走
`warehouse_service.create_movement_from_purchase_arrival` → `warehouse_movement.create_movement`
→ `_post_one_step`，直接写余额与流水。只改入库单，最核心的采购入库不会生成资产。

约定
----
- 只为 `tracking_mode='serial'` 的物料建码；`quantity` 物料直接返回空列表。
- 数量必须整数（设备不可分）；小数直接 400。
- 件号来自 `asset_code_seq`（单行、`FOR UPDATE`），**绝不回收**。
- 资产与关联表在同一事务内写入；调用方负责 commit。
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional, Sequence

from .domain_errors import InvalidError, NotFoundError
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from .asset_code import format_asset_code
from .models import AssetCodeSeq, InventoryAsset, Material, WhDocAsset
from .constants import ASSET_IN_STOCK


async def _reserve_seq(db: AsyncSession, n: int) -> int:
    """预留 n 个连续件号，返回起始值（调用方保证 n >= 1）。

    单行表 + 行锁：并发入库时后来者在锁上等待，必然看到前者已提交的 `next_seq`。
    """
    row = await db.get(AssetCodeSeq, 1, with_for_update=True)
    if row is None:
        # 迁移已插入 id=1；这里兜底（例如测试库缺行），并发下 ON CONFLICT 保证唯一
        await db.execute(text(
            "INSERT INTO asset_code_seq (id, next_seq) VALUES (1, 1) ON CONFLICT (id) DO NOTHING"
        ))
        row = await db.get(AssetCodeSeq, 1, with_for_update=True)
        if row is None:
            raise InvalidError("件号序列初始化失败：请检查 asset_code_seq 表是否被清空")
    start = int(row.next_seq)
    row.next_seq = start + n
    await db.flush()
    return start


def _as_int_qty(qty) -> int:
    """serial 物料的数量必须整数；返回件数。"""
    q = Decimal(str(qty))
    if q != q.to_integral_value():
        raise InvalidError(
            f"一物一码物料的数量必须为整数（当前 {qty}）；请拆分数量或改回「数量记账」",
        )
    n = int(q)
    if n < 0:
        raise InvalidError(f"数量不能为负：{qty}")
    return n


async def allocate_assets_for_inbound(
    db: AsyncSession,
    *,
    material_id: int,
    warehouse_id: int,
    location_id: Optional[int],
    qty,
    unit_cost,
    doc_type: str,
    doc_id: int,
    doc_item_id: Optional[int] = None,
    inbound_at: Optional[datetime] = None,
    purchase_contract_id: Optional[int] = None,
    vendor_serials: Optional[Sequence[str]] = None,
) -> list[InventoryAsset]:
    """为一行入库生成 N 个资产；非 serial 物料返回 []。"""
    material = await db.get(Material, int(material_id))
    if material is None:
        raise NotFoundError(f"物料不存在：{material_id}")
    if (material.tracking_mode or "quantity") != "serial":
        return []

    n = _as_int_qty(qty)
    if n == 0:
        return []

    serials = [s.strip() for s in (vendor_serials or []) if s and s.strip()]
    if serials and len(serials) != n:
        raise InvalidError(
            f"厂商序列号数量（{len(serials)}）与数量（{n}）不一致"
        )
    if serials:
        # 同一物料下 vendor_serial 唯一（`uq_ia_vendor_serial`，非空部分索引）。
        # ⚠️ 必须**预检**，不能等 flush 抛 IntegrityError：本函数在过账中途被调用
        #    （余额与流水已写），asyncpg 的 UniqueViolation 会让整个事务进入 failed 态，
        #    回滚会把这次入库一起丢掉 —— 用户看到的是「入库失败」，实际是序列号重复。
        dup = (await db.execute(
            select(InventoryAsset.vendor_serial).where(
                InventoryAsset.material_id == int(material_id),
                InventoryAsset.vendor_serial.in_(serials),
            )
        )).scalars().all()
        if dup:
            raise InvalidError(
                "序列号已被其它实物占用：" + "、".join(sorted(set(dup)))
                + "（同一物料下序列号必须唯一，请核对是否重复入库）"
            )

    start = await _reserve_seq(db, n)
    snapshot = material.code or ""
    at = inbound_at or datetime.now(timezone.utc)
    cost = Decimal(str(unit_cost or 0))

    assets: list[InventoryAsset] = []
    for i in range(n):
        a = InventoryAsset(
            asset_code=format_asset_code(snapshot, start + i),
            material_id=int(material_id),
            material_code_snapshot=snapshot,
            warehouse_id=int(warehouse_id),
            location_id=int(location_id) if location_id else None,
            status=ASSET_IN_STOCK,
            unit_cost=cost,
            vendor_serial=(serials[i] if serials else None),
            label_status="pending",
            inbound_doc_type=doc_type,
            inbound_doc_id=int(doc_id),
            inbound_at=at,
            inbound_purchase_contract_id=purchase_contract_id,
        )
        db.add(a)
        assets.append(a)

    await db.flush()  # 拿 id，供关联表使用
    for a in assets:
        db.add(WhDocAsset(
            doc_type=doc_type, doc_id=int(doc_id), doc_item_id=doc_item_id,
            asset_id=int(a.id), role="produce",
        ))
    await db.flush()
    return assets


async def assets_for_doc(db: AsyncSession, doc_type: str, doc_id: int) -> list[InventoryAsset]:
    """某张单据关联的资产（按 id 升序）。"""
    rows = (await db.execute(
        select(InventoryAsset)
        .join(WhDocAsset, WhDocAsset.asset_id == InventoryAsset.id)
        .where(WhDocAsset.doc_type == doc_type, WhDocAsset.doc_id == int(doc_id))
        .order_by(InventoryAsset.id)
    )).scalars().all()
    return list(rows)


async def sync_vendor_serials_for_doc(
    db: AsyncSession,
    *,
    doc_type: str,
    doc_id: int,
    material_id: int,
    serials: Sequence[str],
) -> int:
    """把某单据**产出的资产**的 `vendor_serial` 与给定序列号按 id 顺序对齐。

    用于「到货已入库、资产已建码之后补录 / 修改序列号」：建码那一刻序列号还没录，
    事后改单据必须同步资产，否则单据一套、实物一套（两套账）。

    返回实际对齐的资产条数；单据没有产出资产（非 serial 物料 / 未过账 / 已作废）返回 0。

    拒绝条件（不猜、不静默）：
    - 资产不在库（`in_stock` 之外）：标识已随实物离开，改序列号要另走业务单据；
    - 序列号数量与资产数不一致：说明单据数量被改过，无法一一对应；
    - 序列号已被同物料的其它实物占用（`uq_ia_vendor_serial`）。

    传入空序列号列表 = 清空（同步语义：单据上没有，实物上也不该有）。
    """
    rows = (await db.execute(
        select(InventoryAsset)
        .join(WhDocAsset, WhDocAsset.asset_id == InventoryAsset.id)
        .where(
            WhDocAsset.doc_type == doc_type,
            WhDocAsset.doc_id == int(doc_id),
            WhDocAsset.role == "produce",
            InventoryAsset.material_id == int(material_id),
        )
        .order_by(InventoryAsset.id)
    )).scalars().all()
    assets = list(rows)
    if not assets:
        return 0

    clean = [s.strip() for s in (serials or []) if s and s.strip()]

    out_of_stock = [a.asset_code for a in assets if a.status != ASSET_IN_STOCK]
    if out_of_stock:
        raise InvalidError(
            "以下实物已不在库，不能改序列号：" + "、".join(out_of_stock)
            + "（序列号是实物的标识，已随实物离开；请走对应业务单据处理）"
        )

    if clean:
        if len(clean) != len(assets):
            raise InvalidError(
                f"序列号数量（{len(clean)}）与该单据产出的实物数（{len(assets)}）不一致，"
                "无法一一对应；请先核对单据数量"
            )
        mine = [int(a.id) for a in assets]
        taken = (await db.execute(
            select(InventoryAsset.vendor_serial).where(
                InventoryAsset.material_id == int(material_id),
                InventoryAsset.vendor_serial.in_(clean),
                ~InventoryAsset.id.in_(mine),
            )
        )).scalars().all()
        if taken:
            raise InvalidError(
                "序列号已被其它实物占用：" + "、".join(sorted(set(taken)))
                + "（同一物料下序列号必须唯一）"
            )
        for a, s in zip(assets, clean):
            a.vendor_serial = s
    else:
        for a in assets:
            a.vendor_serial = None
    await db.flush()
    return len(assets)


async def asset_vs_balance_issues(db: AsyncSession) -> list[dict]:
    """对账：自有仓 serial 物料的在库资产成本合计 == 余额金额。

    只对 `in_stock` 求和——`delivered`/`consumed` 的货已不在仓里。
    返回差异明细（空列表 = 平）。
    """
    rows = (await db.execute(text("""
        SELECT a.material_id,
               SUM(a.unit_cost) AS asset_amount,
               (SELECT SUM(b.amount) FROM stock_balances b
                 WHERE b.material_id = a.material_id) AS balance_amount
          FROM inventory_assets a
          JOIN materials m ON m.id = a.material_id AND m.tracking_mode = 'serial'
         WHERE a.status = 'in_stock'
         GROUP BY a.material_id
    """))).all()
    out = []
    for r in rows:
        asset_amount = Decimal(str(r.asset_amount or 0))
        balance_amount = Decimal(str(r.balance_amount or 0))
        if abs(asset_amount - balance_amount) > Decimal("0.01"):
            out.append({
                "material_id": int(r.material_id),
                "asset_amount": float(asset_amount),
                "balance_amount": float(balance_amount),
                "diff": float(asset_amount - balance_amount),
            })
    return out


__all__ = [
    "allocate_assets_for_inbound",
    "assets_for_doc",
    "asset_vs_balance_issues",
]

async def serial_material_ids(db: AsyncSession, material_ids: set[int]) -> set[int]:
    """这批物料里哪些是「一物一码」。"""
    if not material_ids:
        return set()
    rows = (await db.execute(
        select(Material.id).where(
            Material.id.in_(material_ids),
            Material.tracking_mode == "serial",
        )
    )).scalars().all()
    return {int(x) for x in rows}


async def pick_assets_fifo(
    db: AsyncSession, *, material_id: int, warehouse_id: int, qty,
) -> list[InventoryAsset]:
    """内部转移按 **FIFO** 选件（R-0291 P3）。

    与出库刻意不同：出库是「发货给人」，必须由人指定哪一台（售后要能答「为什么是这台」）；
    调拨/换仓是「货换位置」，没有这个选择语义，由系统按入库先后代选 ——
    否则内部移动会被迫逐台扫码，实际没人会这么做，最后就是绕开系统。
    """
    n = int(qty)
    rows = (await db.execute(
        select(InventoryAsset)
        .where(
            InventoryAsset.material_id == int(material_id),
            InventoryAsset.warehouse_id == int(warehouse_id),
            InventoryAsset.status == ASSET_IN_STOCK,
        )
        .order_by(InventoryAsset.inbound_at, InventoryAsset.id)
        .limit(n)
        .with_for_update()
    )).scalars().all()
    if len(rows) < n:
        raise InvalidError(
            f"源仓可用实物不足：物资 #{material_id} 需 {n} 件，"
            f"实际可用 {len(rows)} 件（余额与资产不一致时请先对账）",
        )
    return list(rows)


async def bind_doc_assets(
    db: AsyncSession, *, doc_type: str, doc_id: int,
    doc_item_id: Optional[int], asset_ids: Sequence[int], role: str = "deliver",
) -> None:
    """把资产挂到单据明细上（供后续接收/冲销按单回查）。"""
    for aid in asset_ids:
        db.add(WhDocAsset(
            doc_type=doc_type, doc_id=int(doc_id), doc_item_id=doc_item_id,
            asset_id=int(aid), role=role,
        ))
    await db.flush()


async def assets_of_doc_item(
    db: AsyncSession, doc_type: str, doc_id: int, doc_item_id: int,
    *, status: Optional[str] = None,
) -> list[InventoryAsset]:
    stmt = (
        select(InventoryAsset)
        .join(WhDocAsset, WhDocAsset.asset_id == InventoryAsset.id)
        .where(
            WhDocAsset.doc_type == doc_type,
            WhDocAsset.doc_id == int(doc_id),
            WhDocAsset.doc_item_id == int(doc_item_id),
        )
    )
    if status:
        stmt = stmt.where(InventoryAsset.status == status)
    return list((await db.execute(stmt)).scalars().all())
