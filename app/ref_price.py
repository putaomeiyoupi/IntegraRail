# -*- coding: utf-8 -*-
"""物资参考价（R-0326 / 方案 v2.1 §5）。

🔴 **只读缓存，不参与任何记账。**
它不是成本、不是移动平均、不能拿来算库存金额 —— 用途只有一个：
采购员在物资详情里看到「这东西最近大概多少钱」。

口径（方案 §5 定稿）：
- 数据源：`stock_moves` 里 `biz_type='in_purchase'` 的流水（采购入库）；
- 窗口：`occurred_at` 近 N 天，N 取 `app_settings.material.ref_price_window_days`（默认 90）；
- 加权：Σ(数量 × 不含税单价) ÷ Σ数量；
- 窗口内无数据 → 退到**最近一次**到货价；再无 → NULL（不猜）；
- 展示含税 = 加权单价 × (1 + 税率)：税率取最近一次到货合同，
  无则 13% 并在返回值里标 `tax_default=True`（前端据此显示「默认税率」）。
"""
from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from . import models

WINDOW_KEY = "material.ref_price_window_days"
DEFAULT_WINDOW_DAYS = 90
DEFAULT_TAX_RATE = Decimal("0.13")


async def window_days(db: AsyncSession) -> int:
    row = await db.get(models.AppSetting, WINDOW_KEY)
    if row is None:
        return DEFAULT_WINDOW_DAYS
    try:
        n = int(str(row.value).strip())
        return n if 0 < n <= 3650 else DEFAULT_WINDOW_DAYS
    except (TypeError, ValueError):
        return DEFAULT_WINDOW_DAYS


async def _weighted_base(db: AsyncSession, material_id: int, days: int) -> Optional[Decimal]:
    """窗口内加权单价（不含税）；窗口内无数据则退到最近一次到货价。"""
    row = (await db.execute(text("""
        SELECT SUM(qty_delta * unit_cost) / NULLIF(SUM(qty_delta), 0) AS wavg
          FROM stock_moves
         WHERE material_id = :mid
           AND biz_type = 'in_purchase'
           AND qty_delta > 0
           AND occurred_at >= now() - make_interval(days => :days)
    """), {"mid": material_id, "days": days})).first()
    if row and row[0] is not None:
        return Decimal(str(row[0]))

    last = (await db.execute(text("""
        SELECT unit_cost
          FROM stock_moves
         WHERE material_id = :mid AND biz_type = 'in_purchase' AND qty_delta > 0
         ORDER BY occurred_at DESC
         LIMIT 1
    """), {"mid": material_id})).first()
    return Decimal(str(last[0])) if last and last[0] is not None else None


async def _tax_rate(db: AsyncSession, material_id: int) -> tuple[Decimal, bool]:
    """最近一次到货合同的税率；取不到则默认 13%（返回 tax_default=True）。"""
    row = (await db.execute(text("""
        SELECT pc.tax_rate
          FROM stock_moves sm
          JOIN purchase_contracts pc ON pc.id = sm.purchase_contract_id
         WHERE sm.material_id = :mid
           AND sm.biz_type = 'in_purchase'
           AND sm.purchase_contract_id IS NOT NULL
         ORDER BY sm.occurred_at DESC
         LIMIT 1
    """), {"mid": material_id})).first()
    if row and row[0] is not None:
        return Decimal(str(row[0])), False
    return DEFAULT_TAX_RATE, True


async def refresh_material(db: AsyncSession, mat: models.Material) -> dict:
    """刷新单个物资的参考价缓存。返回本次算出的值（便于调用方回显）。"""
    days = await window_days(db)
    base = await _weighted_base(db, int(mat.id), days)
    if base is None:
        mat.ref_price = None
        mat.ref_price_base = None
        mat.ref_price_at = datetime.now(timezone.utc)
        return {"ref_price": None, "ref_price_base": None, "ref_price_at": mat.ref_price_at,
                "tax_rate": None, "tax_default": True, "window_days": days}

    rate, tax_default = await _tax_rate(db, int(mat.id))
    gross = (base * (Decimal(1) + rate)).quantize(Decimal("0.0001"))
    mat.ref_price_base = base.quantize(Decimal("0.0001"))
    mat.ref_price = gross
    mat.ref_price_at = datetime.now(timezone.utc)
    return {"ref_price": float(gross), "ref_price_base": float(base),
            "ref_price_at": mat.ref_price_at, "tax_rate": float(rate),
            "tax_default": tax_default, "window_days": days}


async def refresh_all(db: AsyncSession, *, only_missing: bool = False) -> int:
    """批量刷新（供每日批跑与运维脚本）。返回处理条数。"""
    stmt = select(models.Material)
    if only_missing:
        stmt = stmt.where(models.Material.ref_price_at.is_(None))
    rows = (await db.execute(stmt)).scalars().all()
    for m in rows:
        await refresh_material(db, m)
    await db.flush()
    return len(rows)
