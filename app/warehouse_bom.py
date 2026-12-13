"""套装（BOM）主数据与递归展开 —— **纯读 + 纯计算**，不写库存（2026-11-07）。

设计：`docs/system_design_kit_bom_2026-11-07.md` §3 / §4 / §6。

分工（单一职责，避免"算"与"写"互相纠缠）：
- 本模块 = 读 BOM 树 / 读库存快照 / 算可配套数 / 算耗用计划（**无副作用**）；
- 真正扣余额、写流水在 `warehouse_movement.py`（库存写入点唯一收敛在那里）。

核心口径
--------
``supply(warehouse, x) = stock(x) + (有启用 BOM ? min_c supply(c) / qty_per(x,c) : 0)``

- 递归到叶子（无 BOM）时 ``supply = stock``，天然终止；
- ``stock`` 在最外层 ⇒ 移交扣减时**优先用半成品现有库存**，差额才继续展开；
- 中间层**绝不隐式产出库存**：只在"本来就有库存"时才扣；
- 支持任意层树，深度上限 ``MAX_DEPTH=10``（保存 BOM 时校验，读取时再兜底一次）。
"""
from __future__ import annotations

from decimal import Decimal, ROUND_FLOOR
from typing import Iterable, Optional

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from . import models

MAX_DEPTH = 10
_ZERO = Decimal(0)


def _d(x) -> Decimal:
    return Decimal(str(x or 0))


def floor_or_exact(x: Decimal) -> Decimal:
    """整件取整：正好整数则原值，否则向下取整（设计稿 §7.3.2「只在根节点取整」）。

    纯函数、无副作用；注意与 ``round`` 不同：``1.9999`` 也取 ``1``（不四舍五入）。
    """
    d = _d(x)
    if d == d.to_integral_value():
        return d
    return d.to_integral_value(rounding=ROUND_FLOOR)


# ============================== 读取 ==============================
async def active_edges(db: AsyncSession) -> dict[int, list[tuple[int, Decimal]]]:
    """启用中的 BOM 邻接表：``{父件: [(子件, 每 1 父件用量), …]}``。"""
    rows = (await db.execute(
        select(
            models.MaterialBom.product_material_id,
            models.MaterialBom.component_material_id,
            models.MaterialBom.qty_per,
        )
        .where(models.MaterialBom.is_active.is_(True))
        .order_by(models.MaterialBom.product_material_id, models.MaterialBom.id)
    )).all()
    out: dict[int, list[tuple[int, Decimal]]] = {}
    for pid, cid, qp in rows:
        out.setdefault(int(pid), []).append((int(cid), _d(qp)))
    return out


async def product_ids(db: AsyncSession) -> set[int]:
    rows = (await db.execute(
        select(models.MaterialBom.product_material_id)
        .where(models.MaterialBom.is_active.is_(True))
        .distinct()
    )).scalars().all()
    return {int(x) for x in rows}


async def material_has_bom(db: AsyncSession, material_id: Optional[int]) -> bool:
    if not material_id:
        return False
    hit = await db.scalar(
        select(models.MaterialBom.id)
        .where(
            models.MaterialBom.product_material_id == int(material_id),
            models.MaterialBom.is_active.is_(True),
        )
        .limit(1)
    )
    return hit is not None


async def warehouse_stock(db: AsyncSession, warehouse_id: int) -> dict[int, Decimal]:
    """某仓库存快照（**按物料汇总**，忽略库位维度）。返回正负原值（自有仓正常不会为负）。"""
    rows = (await db.execute(
        select(models.StockBalance.material_id, func.sum(models.StockBalance.qty))
        .where(models.StockBalance.warehouse_id == int(warehouse_id))
        .group_by(models.StockBalance.material_id)
    )).all()
    return {int(mid): _d(q or 0) for mid, q in rows}


async def material_map(db: AsyncSession, ids: Iterable[Optional[int]]) -> dict[int, models.Material]:
    want = {int(i) for i in ids if i}
    if not want:
        return {}
    rows = (await db.execute(
        select(models.Material).where(models.Material.id.in_(want))
    )).scalars().all()
    return {int(m.id): m for m in rows}


def label_of(mat: Optional[models.Material], fallback_id: int) -> str:
    """展示名：优先物资名称，其次编码，最后 ``#id``。"""
    if mat is None:
        return f"#{fallback_id}"
    return (mat.name or mat.code or f"#{fallback_id}")


def path_text(labels: dict[int, str], ids: list[int]) -> str:
    return " → ".join(labels.get(i, f"#{i}") for i in ids)


# ============================== 递归计算 ==============================
def supply_qty(edges: dict[int, list[tuple[int, Decimal]]],
               stock: dict[int, Decimal], material_id: int) -> Decimal:
    """``supply(x)``：现有库存 + 由子件可组装出的数量（多层递归，带 memo）。"""
    memo: dict[int, Decimal] = {}
    return _supply(material_id, edges, stock, memo, 0)


def _supply(mid: int, edges, stock, memo: dict[int, Decimal], depth: int) -> Decimal:
    if mid in memo:
        return memo[mid]
    if depth > MAX_DEPTH:
        raise HTTPException(400, f"BOM 层级超过 {MAX_DEPTH} 层，请检查套装组成")
    own = stock.get(mid, _ZERO)
    kids = edges.get(mid) or []
    if not kids:
        memo[mid] = own
        return own
    built: Optional[Decimal] = None
    for cid, qp in kids:
        if qp <= 0:
            continue
        cap = _supply(cid, edges, stock, memo, depth + 1) / qp
        built = cap if built is None else min(built, cap)
    total = own + (built if built is not None else _ZERO)
    memo[mid] = total
    return total


def bottleneck(edges: dict[int, list[tuple[int, Decimal]]], stock: dict[int, Decimal],
               root: int) -> dict:
    """找出限制 ``supply(root)`` 的**最深**卡点。

    返回 ``{"path_ids": [...], "leaf_id": n, "stock_qty": d, "qty_per": d}``；
    ``qty_per`` 是"每 1 个 root 需要的叶子数量"（沿路径累乘），可直接写进文案。
    无 BOM（纯叶子）时 path 只有自己，视为自身库存即卡点。
    """
    path, leaf, leaf_qp, leaf_stock = _walk(root, edges, stock, [root], 0)
    total_per = _ZERO
    for qp in leaf_qp:
        total_per = qp if total_per == 0 else total_per * qp
    return {
        "path_ids": path,
        "leaf_id": leaf,
        "stock_qty": leaf_stock,
        "qty_per": total_per,
    }


def _walk(mid, edges, stock, path, depth):
    """→ (最深路径, 叶子 id, 路径上各边 qty_per 列表, 叶子库存)。"""
    if depth > MAX_DEPTH:
        raise HTTPException(400, f"BOM 层级超过 {MAX_DEPTH} 层，请检查套装组成")
    kids = edges.get(mid) or []
    if not kids:
        return path, mid, [], stock.get(mid, _ZERO)
    best = None  # (per, -len(path), path, leaf, qps, leaf_stock)
    for cid, qp in kids:
        if qp <= 0:
            continue
        sub = supply_qty(edges, stock, cid)
        per = sub / qp
        cpath, cleaf, cqps, cstock = _walk(cid, edges, stock, path + [cid], depth + 1)
        key = (per, -len(cpath))
        if best is None or key < best[0]:
            best = (key, cpath, cleaf, [qp] + cqps, cstock)
    return best[1], best[2], best[3], best[4]


# ============================== 成环 / 深度 ==============================
def path_between(edges: dict[int, list[tuple[int, Decimal]]], start: int, target: int,
                 _seen: Optional[set[int]] = None) -> Optional[list[int]]:
    """从 ``start`` 沿子件方向能否走到 ``target``；返回路径（含两端）或 None。"""
    if start == target:
        return [start]
    seen = _seen if _seen is not None else set()
    if start in seen:
        return None
    seen.add(start)
    for cid, _ in edges.get(start) or []:
        sub = path_between(edges, cid, target, seen)
        if sub is not None:
            return [start] + sub
    return None


def validate_graph(edges: dict[int, list[tuple[int, Decimal]]],
                   labels: dict[int, str]) -> None:
    """全图校验：任何环 / 任何节点深度 > MAX_DEPTH 都拒绝（保存 / 重新启用时调用）。"""
    # 1) 成环：DFS 三色标记，记录栈以给出可读路径
    WHITE, GRAY, BLACK = 0, 1, 2
    color: dict[int, int] = {}
    stack: list[int] = []

    def dfs(node: int) -> Optional[list[int]]:
        color[node] = GRAY
        stack.append(node)
        for cid, _ in edges.get(node) or []:
            c = color.get(cid, WHITE)
            if c == GRAY:
                i = stack.index(cid)
                return stack[i:] + [cid]
            if c == WHITE:
                hit = dfs(cid)
                if hit:
                    return hit
        stack.pop()
        color[node] = BLACK
        return None

    for node in list(edges):
        if color.get(node, WHITE) == WHITE:
            cyc = dfs(node)
            if cyc:
                raise HTTPException(
                    400, f"BOM 成环：{path_text(labels, cyc)}（请先解除该环再保存）"
                )

    # 2) 深度：depth(叶子)=1，其余 = 1 + max(子)
    depth_memo: dict[int, int] = {}

    def depth(node: int, seen: set[int]) -> int:
        if node in depth_memo:
            return depth_memo[node]
        if node in seen:
            return MAX_DEPTH + 1     # 理论上前面已拦；兜底
        kids = edges.get(node) or []
        d = 1 if not kids else 1 + max(depth(c, seen | {node}) for c, _ in kids)
        depth_memo[node] = d
        return d

    for node in list(edges):
        d = depth(node, set())
        if d > MAX_DEPTH:
            raise HTTPException(
                400,
                f"BOM 层级超过 {MAX_DEPTH} 层（当前 {d} 层），请减少嵌套层数",
            )
