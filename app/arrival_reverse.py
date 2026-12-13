# -*- coding: utf-8 -*-
"""供需匹配 v6：采购到货 → 供货到货的**反推计划**（纯函数，不读库、不写库）。

设计真源：`docs/system_design_supply_demand_match_v6_2026-11-12.md` §3 / §4 / §11
与 `app/arrival_cover.py` 的关系：
- `arrival_cover` 回答「最多能配套多少套」；
- 本模块回答「本次该不该建供货到货单、建多少套、每张采购到货被消费多少件」，
  输出一份**写入计划**交给路由层在同一事务内落库（单号分配 / ACL / 作废守卫属路由层）。

纯函数不连库，故所有 DB 事实由调用方传入：
- `edges`：`warehouse_bom.active_edges()` 同形，只含启用的 BOM 行；
- `arrivals`：归属本供货下单的、未作废采购到货，按物料给出**尚未被消费**的件数；
- `already_generated`：该供货下单已生成的到货单套数之和（用于算增量，防重复建单）。

⚠️ 手工采购单（`purchase_orders.supply_shipment_id IS NULL`）由路由层直接跳过，
不进入本模块 —— 它是合法形态（C4），不触发反推。
"""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, Iterable, List, Mapping, Optional, Tuple

from .arrival_cover import cover_sets, finalize_sets

MAX_DEPTH = 10
_Q4 = Decimal("0.0001")
_ONE = Decimal("1")
_ZERO = Decimal("0")

Edges = Mapping[int, Iterable[Tuple[int, Decimal]]]


def _d(x) -> Decimal:
    """与 `arrival_cover._d` / `warehouse_bom._d` 同口径：一律走 Decimal(str(x))。"""
    return Decimal(str(x if x is not None else 0))


def _q4(x) -> Decimal:
    return _d(x).quantize(_Q4, rounding=ROUND_HALF_UP)


def path_usage(edges: Edges, root: int, target: int) -> Decimal:
    """每 1 套 `root` 需要 `target` 多少件：`root → target` 所有路径的累乘之**和**。

    与 `arrival_cover.per_set_usage` 的区别：后者展开到**叶子**，
    这里在命中 `target` 即停 —— 因为采购件可能就是中间层（whole 或跨层混买的半成品）。
    菱形（同一 target 被多条路径引用）按路径求和，口径 A。
    """
    total = _ZERO

    def walk(mid: int, factor: Decimal, depth: int, seen: frozenset) -> None:
        nonlocal total
        if depth > MAX_DEPTH:
            raise ValueError(f"BOM 层级超过 {MAX_DEPTH} 层，请检查套装组成")
        if mid in seen:
            raise ValueError("BOM 成环，请先用 warehouse_bom.validate_graph 校验")
        if mid == target:
            total += factor
            return
        for cid, qp in (edges.get(mid) or []):
            q = _d(qp)
            if q <= 0:
                continue
            walk(int(cid), factor * q, depth + 1, seen | {mid})

    walk(int(root), _ONE, 0, frozenset())
    return _q4(total)


def plan_reverse(
    edges: Edges,
    arrivals: Optional[List[Mapping]],
    root: int,
    *,
    already_generated: Decimal = _ZERO,
    is_whole_unit: bool = True,
) -> Dict:
    """产出一份写入计划。

    `arrivals` 每项形如 ``{"id": 采购到货 id, "material_id": 物料 id, "available": 可用件数}``，
    `available` 应是「该到货单 qty − 已被 supply_arrival_sources 消费量」，由路由层算好。

    返回 ``{"delta_sets", "sources", "reason", "cover_sets"}``：
    - `delta_sets <= 0` ⇒ 路由层**不建单**（未凑齐 / 已全部生成），散件留池；
    - `sources` 每项 = 该采购到货本次被消费的件数与每套用量快照，直接可写
      `supply_arrival_sources(qty_pieces, qty_per_snapshot)`；
    - 消费件数按 `min(available, delta × 每套用量)` 分配，绝不超过可用量，
      富余部分留给下一次反推。
    """
    rows = list(arrivals or [])
    pool: Dict[int, Decimal] = {}
    for r in rows:
        mid, qty = int(r["material_id"]), _d(r.get("available"))
        if qty > 0:
            pool[mid] = pool.get(mid, _ZERO) + qty

    cover = cover_sets(edges, pool, root)
    final = finalize_sets(cover, is_whole_unit)
    delta = _q4(final - _d(already_generated))
    if delta <= 0:
        return {
            "delta_sets": _ZERO,
            "sources": [],
            "reason": "no_new_full_set" if cover > 0 else "no_arrivals",
            "cover_sets": cover,
        }

    sources = []
    for r in rows:
        mid, qty = int(r["material_id"]), _d(r.get("available"))
        if qty <= 0:
            continue
        per = path_usage(edges, root, mid)
        if per <= 0:
            # 采购件不在该成品的 BOM 路径上（异常形状）⇒ 不消费、不报错，
            # 由路由层的守恒守卫决定是否拦；计划层保持保守。
            continue
        consume = min(qty, _q4(delta * per))
        if consume <= 0:
            continue
        sources.append({
            "purchase_arrival_id": int(r["id"]),
            "material_id": mid,
            "qty_pieces": consume,
            "qty_per_snapshot": per,
        })

    return {
        "delta_sets": delta,
        "sources": sources,
        "reason": "ok",
        "cover_sets": cover,
    }
