# -*- coding: utf-8 -*-
"""供需匹配 v6：采购到货 → 供货到货的覆盖量计算（纯函数，不读库、不写库）。

设计真源：`docs/system_design_supply_demand_match_v6_2026-11-12.md` §4 / §5 / §11
口径（用户 2026-11-12 裁定 A）：
- 多级 BOM 跨层混买与**菱形 BOM**统一用「叶子当量池」处理；
- 每 1 套成品对某叶子的用量 = 各路径 `qty_per` 累乘之**和**
  （菱形求和；不是 `min`、不是单条路径的乘积）；
- 所有归属采购到货（含中间层）折成叶子当量汇入池，
  `可配套套数 = min over 叶子 (pool[leaf] / need[leaf])`；
- 根节点按**成品物资**的 `is_whole_unit` 决定是否 `floor_or_exact`，只取整一次。

与 `warehouse_bom._supply` 的分工（重要，勿互相复用）：
- `_supply` 是**库存展示口径**：各成品独立估算，共享子件合计允许大于实际；
- 本模块是**守恒口径**：结果直接决定 v6 自动生成的供货到货单数量，
  共享节点必须被所有路径共同消耗，不能靠 memo 各返回一份。

入参 `edges` 与 `warehouse_bom.active_edges()` 同形：
`{父件 material_id: [(子件 material_id, 每 1 父件用量 Decimal), ...]}`，只含启用行。
成环 / 深度由 `warehouse_bom.validate_graph()` 前置保证，本模块另设兜底。
"""
from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Dict, Iterable, Mapping, Optional, Tuple

from .warehouse_bom import floor_or_exact

MAX_DEPTH = 10
_Q4 = Decimal("0.0001")
_ONE = Decimal("1")
_ZERO = Decimal("0")

Edges = Mapping[int, Iterable[Tuple[int, Decimal]]]


def _d(x) -> Decimal:
    return Decimal(str(x if x is not None else 0))


def _q4(x) -> Decimal:
    return _d(x).quantize(_Q4, rounding=ROUND_HALF_UP)


def per_set_usage(edges: Edges, root: int) -> Dict[int, Decimal]:
    """每 1 套 `root` 需要各叶子多少件。

    沿 BOM 边累乘到没有启用子件的节点（叶子）；**菱形按路径求和**：
    X←1B+1C，B←2D，C←3D ⇒ ``{D: 5}``（2 + 3），不是 2、也不是 6。
    `root` 自身无 BOM 时返回 ``{root: 1}``（whole 整件采购形态）。
    """
    out: Dict[int, Decimal] = {}

    def walk(mid: int, factor: Decimal, depth: int, seen: frozenset) -> None:
        if depth > MAX_DEPTH:
            raise ValueError(f"BOM 层级超过 {MAX_DEPTH} 层，请检查套装组成")
        if mid in seen:
            raise ValueError("BOM 成环，请先用 warehouse_bom.validate_graph 校验")
        kids = list(edges.get(mid) or [])
        if not kids:
            out[mid] = out.get(mid, _ZERO) + factor
            return
        for cid, qp in kids:
            q = _d(qp)
            if q <= 0:
                continue
            walk(int(cid), factor * q, depth + 1, seen | {mid})

    walk(int(root), _ONE, 0, frozenset())
    return {leaf: _q4(v) for leaf, v in out.items() if _q4(v) > 0}


def leaf_pool(edges: Edges, arrivals: Optional[Mapping[int, Decimal]]) -> Dict[int, Decimal]:
    """把按物料汇总的归属采购到货量折算成叶子当量池。

    - 叶子物料：1 件 = 自身 1 当量；
    - 中间层物料：按其 BOM 子树展开（1 件 B = 3D + 1E 之类）；
    - 同一叶子被多条路径 / 多个物料贡献时**累加**，这正是菱形与混级能统一处理的原因。
    """
    pool: Dict[int, Decimal] = {}
    for mid, qty in (arrivals or {}).items():
        q = _d(qty)
        if q <= 0:
            continue
        for leaf, per in per_set_usage(edges, int(mid)).items():
            pool[leaf] = pool.get(leaf, _ZERO) + per * q
    return {leaf: _q4(v) for leaf, v in pool.items()}


def cover_sets(edges: Edges, arrivals: Optional[Mapping[int, Decimal]], root: int) -> Decimal:
    """本次归属采购到货最多能配套出多少套 `root`（4 位小数，未取整）。

    纯加法 + 全局 `min` ⇒ 结果与 BOM 边的遍历顺序无关，
    不会像 `warehouse_bom._supply` 的 memo 那样把共享节点重复计入。
    """
    need = per_set_usage(edges, root)
    if not need:
        return _ZERO
    pool = leaf_pool(edges, arrivals)
    caps = [pool.get(leaf, _ZERO) / q for leaf, q in need.items() if q > 0]
    return _q4(min(caps)) if caps else _ZERO


def finalize_sets(sets: Decimal, is_whole_unit: bool) -> Decimal:
    """根节点取整：`True` → `floor_or_exact`（非四舍五入）；`False` → 保留 4 位小数。

    判据由调用方取**成品编码**的 `materials.is_whole_unit` 列值传入，子件标志不参与。
    返回 0 表示「未凑齐」⇒ v6 写路径不生成供货到货单，散件留池。
    """
    q = _q4(sets)
    return floor_or_exact(q) if is_whole_unit else q
