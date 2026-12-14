# -*- coding: utf-8 -*-
"""单位口径守卫：单据行单位必须 = 物料码的库存单位（2026-12-13 终局 A）。

**唯一判据**（用户定调）：采购、供货、仓储、实物码一律以 `materials.unit` 为准。
合同明细行上的「单位」不是独立口径，只是物料码单位的镜像 ——
不允许在单据上按包装（箱 / 筐 / 托）另立单位，也不保留行级折算率
（0026 已删除 `stock_qty_per_purchase_unit` / `stock_qty` 两列）。

为什么收得这么紧：
- 供货链路没有「折算 → 快照」的通道，`transfer_records.qty` 会**直接**写库存流水；
  一旦行单位是「箱」，移交就按箱扣库存，账实差一个数量级且事后无法从单据反推。
- 采购侧曾用「行折算率 + 到货快照」兜住这一点，但那等于在单据上维护第二套数量真源；
  同一物料码在两张单据/两个模块里各有一套量纲，长期必然漂移。
- 包装差异的正确表达位置是物料主数据（整件 / BOM），不是合同行。

若将来业务确需「客户按箱签、库存按个」，正确做法是给**两侧同时**引入交易单位 +
在写库存处固化快照（独立改造），而不是只放开一侧。
"""
from __future__ import annotations

from typing import Optional


def _norm(v) -> str:
    return (v or "").strip()


def unit_issue(unit, stock_unit, *, side: str = "合同", code: Optional[str] = None) -> Optional[str]:
    """行单位与物料码库存单位不一致时返回中文原因；一致/未知时返回 None。

    Args:
        unit: 单据行上的单位（用户输入 / 导入单元格）。
        stock_unit: `materials.unit`（物料码的库存单位）。
        side: 文案里的业务侧（「采购」/「供货」），只影响可读性。
        code: 物料编码，给了就点名叫用户核对哪个码。
    """
    u, s = _norm(unit), _norm(stock_unit)
    if not u or not s or u == s:
        return None
    who = f"物料码「{code}」" if code else "物料码"
    return (
        f"{side}明细单位「{u}」必须与{who}的库存单位「{s}」一致"
        "（单位由物料码决定，不在单据上按包装另设；如确需按箱/托计量，"
        "请先在物料主数据把包装差异建模为整件或 BOM）"
    )
