"""仓库 · 对账（R-0336 4B：从 warehouse.py 按域拆出）。"""
from __future__ import annotations

import logging
from typing import List

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from .. import schemas
from ..database import get_db
from .. import asset_service
from ..money import _d
from .warehouse import (
    _READ, _now,
)

async def _reconcile_biz_movement(db: AsyncSession, issues: list[dict]) -> None:
    """⓪ 业务单据 ↔ 移动单：命中即向 issues 追加差异行。"""
    # ---------- ⓪ 业务单据 ↔ 移动单（v4：每张到货/移交必须挂一张未作废移动单）----------
    # ⚠️ 2026-11-09 删除「仓库启用前历史单据默认排除」机制（`include_legacy` / `since` /
    #    `excluded_legacy`）。原实现按「首张未作废移库单时间」切分，本意是排除"从无仓库
    #    模块的旧版本升级上来"的历史行；但首次部署后新库没有这类行，且"先到货、后调拨"
    #    是常规业务顺序 ⇒ 分界线一旦冻结，反而会把启用仓库前的**正常**到货单静默跳过检查。
    #    现在 ⓪ 组恒检查全量单据。
    rows = (await db.execute(text("""
        SELECT pa.id, pa.arrival_no, m.name AS material_name
          FROM purchase_arrivals pa
          JOIN purchase_items pi ON pi.id = pa.item_id
          JOIN materials m ON m.id = pi.material_id
         WHERE pa.voided_at IS NULL
           AND pi.deleted_at IS NULL
           AND NOT EXISTS (
                SELECT 1 FROM wh_movement_links l
                  JOIN wh_transfer_orders t ON t.id = l.movement_id
                 WHERE l.source_type = 'purchase_arrival'
                   AND l.source_id = pa.id
                   AND t.status <> 'void'
           )
         ORDER BY pa.id
    """))).all()
    for r in rows:
        issues.append({"group": "arrival_vs_wh_doc", "key": f"采购到货 {r.arrival_no}（{r.material_name}）",
                       "expected": 1, "actual": 0,
                       "note": "已到货但无未作废移动单（供应商仓→目的仓）"})

    rows = (await db.execute(text("""
        SELECT ss.id, ss.shipment_no, m.name AS material_name
          FROM supply_shipments ss
          JOIN supply_items si ON si.id = ss.item_id
          JOIN materials m ON m.id = si.material_id
         WHERE ss.kind = 'arrive'
           AND ss.voided_at IS NULL
           AND si.deleted_at IS NULL
           -- 套装（BOM）成品到货**本就不该有移动单**（货已按组件入库），跳过 ⓪ 组
           AND NOT EXISTS (
                SELECT 1 FROM material_boms mb
                 WHERE mb.product_material_id = si.material_id
                   AND mb.is_active
           )
           AND NOT EXISTS (
                SELECT 1 FROM wh_movement_links l
                  JOIN wh_transfer_orders t ON t.id = l.movement_id
                 WHERE l.source_type = 'supply_arrival'
                   AND l.source_id = ss.id
                   AND t.status <> 'void'
           )
         ORDER BY ss.id
    """))).all()
    for r in rows:
        issues.append({"group": "arrival_vs_wh_doc", "key": f"供货到货 {r.shipment_no}（{r.material_name}）",
                       "expected": 1, "actual": 0,
                       "note": "已到货但无未作废移动单（需先完成供需匹配）"})

    rows = (await db.execute(text("""
        SELECT tr.id, tr.transfer_no, COALESCE(m.name, '（无关联到货）') AS material_name
          FROM transfer_records tr
          LEFT JOIN supply_shipments ss ON ss.id = tr.shipment_id
          LEFT JOIN supply_items si ON si.id = ss.item_id
          LEFT JOIN materials m ON m.id = si.material_id
         WHERE tr.voided_at IS NULL
           AND NOT EXISTS (
                SELECT 1 FROM wh_movement_links l
                  JOIN wh_transfer_orders t ON t.id = l.movement_id
                 WHERE l.source_type = 'transfer_record'
                   AND l.source_id = tr.id
                   AND t.status <> 'void'
           )
         ORDER BY tr.id
    """))).all()
    for r in rows:
        issues.append({"group": "arrival_vs_wh_doc", "key": f"移交 {r.transfer_no}（{r.material_name}）",
                       "expected": 1, "actual": 0,
                       "note": "已移交但无未作废移动单（我方仓→客户仓）"})



async def _reconcile_movement_legs(db: AsyncSession, issues: list[dict]) -> None:
    """⓪b 移动单两腿守恒：命中即向 issues 追加差异行。"""
    # ---------- ⓪b 移动单两腿守恒（出库数量/金额 = 入库）----------
    # ⚠️ 必须排除组装流水（out_assemble / in_assemble）：套装移交的「组件出 → 成品入」
    #    物理上就不守恒（花苗 3 株 + 育苗土 6 kg → 盆栽 3 套），跨物料求和必然不为 0。
    #    设计文档明确「组装的两条流水不参与该组」（system_design_kit_bom §12）。
    #    实测（R-0255）：不排除时每做一次套装移交，对账就永久报一条 -6 的假差异。
    rows = (await db.execute(text("""
        SELECT t.id, t.order_no, t.movement_type,
               COALESCE(SUM(s.qty_delta), 0)    AS sum_qty,
               COALESCE(SUM(s.amount_delta), 0) AS sum_amount
          FROM wh_transfer_orders t
          LEFT JOIN stock_moves s
                 ON s.doc_type = 'movement' AND s.doc_id = t.id
                AND s.biz_type NOT IN ('out_assemble', 'in_assemble')
         WHERE t.status IN ('posted', 'received')
         GROUP BY t.id, t.order_no, t.movement_type
        HAVING COALESCE(SUM(s.qty_delta), 0) <> 0
            OR COALESCE(SUM(s.amount_delta), 0) <> 0
         ORDER BY t.id
    """))).all()
    for r in rows:
        issues.append({"group": "movement_legs", "key": f"移动单 {r.order_no}（{r.movement_type}）",
                       "expected": 0, "actual": float(_d(r.sum_qty)),
                       "note": f"两腿不守恒：Σ数量差={r.sum_qty}，Σ金额差={r.sum_amount}"})



async def _reconcile_return_direction(db: AsyncSession, issues: list[dict]) -> None:
    """退回单方向：命中即向 issues 追加差异行。"""
    # ---------- 退回单方向（R-0325） ----------
    # `movement_legs` 只查 doc_type='movement'，而退回单写的是 doc_type='transfer'（沿用
    # _write_move 的约定）⇒ 方向写反了不会被上面那组抓到。这里单列一组：
    #   客户退回 = customer → self；采购退货 = self → supplier。其余组合一律异常。
    rows = (await db.execute(text("""
        SELECT t.id, t.order_no, fw.owner_type AS f_owner, tw.owner_type AS t_owner
          FROM wh_transfer_orders t
          JOIN warehouses fw ON fw.id = t.from_warehouse_id
          JOIN warehouses tw ON tw.id = t.to_warehouse_id
         WHERE t.movement_type = 'return'
           AND t.status IN ('posted', 'received')
           AND NOT (
                 (fw.owner_type = 'customer' AND tw.owner_type = 'self')
              OR (fw.owner_type = 'self'     AND tw.owner_type = 'supplier')
           )
         ORDER BY t.id
    """))).all()
    for r in rows:
        issues.append({
            "group": "return_direction",
            "key": f"退回单 {r.order_no}",
            "expected": "customer→self 或 self→supplier",
            "actual": f"{r.f_owner}→{r.t_owner}",
            "note": "退回方向不在允许集合内（库存会流向错误的仓）",
        })



async def _reconcile_balance_moves(db: AsyncSession, issues: list[dict]) -> None:
    """① 余额 ↔ 流水：命中即向 issues 追加差异行。"""
    # ---------- ① 余额 ↔ 流水 ----------
    rows = (await db.execute(text("""
        SELECT b.warehouse_id, b.location_id, b.material_id,
               b.qty, b.amount,
               COALESCE(m.sum_qty, 0)    AS calc_qty,
               COALESCE(m.sum_amount, 0) AS calc_amount
          FROM stock_balances b
          LEFT JOIN (
                SELECT warehouse_id, location_id, material_id,
                       SUM(qty_delta)    AS sum_qty,
                       SUM(amount_delta) AS sum_amount
                  FROM stock_moves
                 GROUP BY warehouse_id, location_id, material_id
          ) m ON m.warehouse_id = b.warehouse_id
             AND m.material_id  = b.material_id
             AND m.location_id IS NOT DISTINCT FROM b.location_id
         JOIN materials mat ON mat.id = b.material_id
         WHERE COALESCE(mat.tracking_mode, 'quantity') <> 'serial'
           AND (b.qty <> COALESCE(m.sum_qty, 0)
                OR b.amount <> COALESCE(m.sum_amount, 0))
         ORDER BY b.warehouse_id, b.material_id
    """))).all()
    for r in rows:
        loc = r.location_id if r.location_id is not None else "-"
        key = f"仓 {r.warehouse_id} · 物料 {r.material_id} · 库位 {loc}"
        if _d(r.qty) != _d(r.calc_qty):
            issues.append({"group": "balance_vs_moves", "key": key,
                           "expected": float(_d(r.calc_qty)), "actual": float(_d(r.qty)),
                           "note": "数量：Σ流水 ≠ 余额"})
        if _d(r.amount) != _d(r.calc_amount):
            issues.append({"group": "balance_vs_moves", "key": key,
                           "expected": float(_d(r.calc_amount)), "actual": float(_d(r.amount)),
                           "note": "金额：Σ流水 ≠ 余额"})



async def _reconcile_balance_snapshot(db: AsyncSession, issues: list[dict]) -> None:
    """② 流水快照 ↔ 余额：命中即向 issues 追加差异行。"""
    # ---------- ② 最后一条流水的快照 ↔ 当前余额（抓「绕过流水改余额」）----------
    rows = (await db.execute(text("""
        SELECT b.warehouse_id, b.location_id, b.material_id,
               b.qty, b.amount, lm.balance_qty, lm.balance_amount
          FROM stock_balances b
          JOIN (
                SELECT DISTINCT ON (warehouse_id, location_id, material_id)
                       warehouse_id, location_id, material_id, balance_qty, balance_amount
                  FROM stock_moves
                 ORDER BY warehouse_id, location_id, material_id, id DESC
          ) lm ON lm.warehouse_id = b.warehouse_id
              AND lm.material_id  = b.material_id
              AND lm.location_id IS NOT DISTINCT FROM b.location_id
         JOIN materials mat ON mat.id = b.material_id
         WHERE COALESCE(mat.tracking_mode, 'quantity') <> 'serial'
           AND (lm.balance_qty <> b.qty OR lm.balance_amount <> b.amount)
         ORDER BY b.warehouse_id, b.material_id
    """))).all()
    for r in rows:
        loc = r.location_id if r.location_id is not None else "-"
        key = f"仓 {r.warehouse_id} · 物料 {r.material_id} · 库位 {loc}"
        if _d(r.balance_qty) != _d(r.qty):
            issues.append({"group": "balance_snapshot", "key": key,
                           "expected": float(_d(r.balance_qty)), "actual": float(_d(r.qty)),
                           "note": "最后一条流水的余额快照 ≠ 当前数量"})
        if _d(r.balance_amount) != _d(r.amount):
            issues.append({"group": "balance_snapshot", "key": key,
                           "expected": float(_d(r.balance_amount)), "actual": float(_d(r.amount)),
                           "note": "最后一条流水的金额快照 ≠ 当前金额"})



async def _reconcile_purchase_arrived(db: AsyncSession, issues: list[dict]) -> None:
    """③ 采购累加列 ↔ 到货明细：命中即向 issues 追加差异行。"""
    # ---------- ③ 采购明细累加列 ↔ 到货明细 ----------
    rows = (await db.execute(text("""
        SELECT pi.id AS item_id, m.name AS material_name, pi.arrived_qty,
               COALESCE(a.q, 0) AS calc_qty
          FROM purchase_items pi
          JOIN materials m ON m.id = pi.material_id
          LEFT JOIN (
                SELECT item_id, SUM(qty) AS q
                  FROM purchase_arrivals
                 WHERE voided_at IS NULL
                 GROUP BY item_id
          ) a ON a.item_id = pi.id
         WHERE pi.deleted_at IS NULL
           AND pi.arrived_qty <> COALESCE(a.q, 0)
         ORDER BY pi.id
    """))).all()
    for r in rows:
        issues.append({"group": "arrived_qty", "key": f"采购明细 {r.item_id}（{r.material_name}）",
                       "expected": float(_d(r.calc_qty)), "actual": float(_d(r.arrived_qty)),
                       "note": "已到货数 ≠ Σ到货单（未作废）"})



async def _reconcile_supply_ordered(db: AsyncSession, issues: list[dict]) -> None:
    """④ 供货已下单 ↔ 下单行：命中即向 issues 追加差异行。"""
    # ---------- ④ 供货明细「已下单数」↔ 下单行 ----------
    rows = (await db.execute(text("""
        SELECT si.id AS item_id, m.name AS material_name, si.delivered_qty,
               COALESCE(s.q, 0) AS calc_qty
          FROM supply_items si
          JOIN materials m ON m.id = si.material_id
          LEFT JOIN (
                SELECT item_id, SUM(qty) AS q
                  FROM supply_shipments
                 WHERE kind = 'order' AND voided_at IS NULL
                 GROUP BY item_id
          ) s ON s.item_id = si.id
         WHERE si.deleted_at IS NULL
           AND si.delivered_qty <> COALESCE(s.q, 0)
         ORDER BY si.id
    """))).all()
    for r in rows:
        issues.append({"group": "delivered_qty", "key": f"供货明细 {r.item_id}（{r.material_name}）",
                       "expected": float(_d(r.calc_qty)), "actual": float(_d(r.delivered_qty)),
                       "note": "已下单数 ≠ Σ下单行（未作废）"})



async def _reconcile_supply_transferred(db: AsyncSession, issues: list[dict]) -> None:
    """⑤ 供货已移交 ↔ 移交记录：命中即向 issues 追加差异行。"""
    # ---------- ⑤ 供货明细「已移交」↔ 移交记录 ----------
    # 移交挂在到货行（shipment_id）上，要经 supply_shipments.item_id 回到明细。
    rows = (await db.execute(text("""
        SELECT si.id AS item_id, m.name AS material_name, si.transferred_qty,
               COALESCE(t.q, 0) AS calc_qty
          FROM supply_items si
          JOIN materials m ON m.id = si.material_id
          LEFT JOIN (
                SELECT ss.item_id, SUM(tr.qty) AS q
                  FROM transfer_records tr
                  JOIN supply_shipments ss ON ss.id = tr.shipment_id
                 WHERE tr.voided_at IS NULL
                 GROUP BY ss.item_id
          ) t ON t.item_id = si.id
         WHERE si.deleted_at IS NULL
           AND si.transferred_qty <> COALESCE(t.q, 0)
         ORDER BY si.id
    """))).all()
    for r in rows:
        issues.append({"group": "transferred_qty", "key": f"供货明细 {r.item_id}（{r.material_name}）",
                       "expected": float(_d(r.calc_qty)), "actual": float(_d(r.transferred_qty)),
                       "note": "已移交数 ≠ Σ移交记录（未作废）"})



async def _reconcile_kit_negative(db: AsyncSession, issues: list[dict]) -> None:
    """⑥ 套装组件余额为负：命中即向 issues 追加差异行。"""
    # ---------- ⑥ 套装：我方仓组件余额为负（正常组装逻辑不会出现）----------
    # 判据：自有仓的出库一律走 `apply_out_normal`（不足直接 400），所以负余额只可能来自
    # 「绕过写入路径」（直连 SQL / 错误的冲销）。出现即为差异，不做自动修正。
    rows = (await db.execute(text("""
        SELECT b.warehouse_id, w.name AS warehouse_name, b.material_id,
               m.code AS material_code, m.name AS material_name, b.qty
          FROM stock_balances b
          JOIN warehouses w ON w.id = b.warehouse_id
          JOIN materials m ON m.id = b.material_id
         WHERE w.owner_type = 'self' AND b.qty < 0
           AND COALESCE(m.tracking_mode, 'quantity') <> 'serial'
         ORDER BY b.warehouse_id, b.material_id
    """))).all()
    for r in rows:
        issues.append({
            "group": "kit_negative",
            "key": f"仓 {r.warehouse_name} · 物料 {r.material_code}（{r.material_name}）",
            "expected": 0, "actual": float(_d(r.qty)),
            "note": "我方仓组件余额为负：正常出库/组装不会出现，疑似绕过库存写入路径",
        })



async def _reconcile_arrival_dest(db: AsyncSession, issues: list[dict]) -> schemas.ArrivalDestDeviation | None:
    """观察项：实际到仓偏离（观察项失败不影响对账结论，异常时返回 None）。"""
    # ---------- 观察项：采购到货「实际到仓」≠「下单收货仓」的分布 ----------
    # 不是差异（不进 issues、不影响 ok）：同一条采购明细分批到不同仓是允许的业务。
    # 这里只统计它有多常见 —— 跑一段时间后用它决定要不要收紧成硬约束（R-0250 后续）。
    # 观察项自身失败（例如历史库缺列）不得拖垮对账主结论，故兜底为 None。
    dest_dev = None
    try:
        stat = (await db.execute(text(
            """
            SELECT count(*) AS total,
                   count(*) FILTER (WHERE pa.warehouse_id <> po.deliver_to_warehouse_id) AS deviated
              FROM purchase_arrivals pa
              JOIN purchase_orders po
                ON po.contract_id = pa.contract_id AND po.order_no = pa.order_no
             WHERE pa.voided_at IS NULL AND pa.order_no IS NOT NULL
            """
        ))).one()
        unlinked = int((await db.execute(text(
            "SELECT count(*) FROM purchase_arrivals WHERE voided_at IS NULL AND order_no IS NULL"
        ))).scalar() or 0)
        samples = (await db.execute(text(
            """
            SELECT pa.arrival_no, pa.order_no, pa.qty,
                   wo.name AS ordered_to, wa.name AS arrived_at
              FROM purchase_arrivals pa
              JOIN purchase_orders po
                ON po.contract_id = pa.contract_id AND po.order_no = pa.order_no
              JOIN warehouses wo ON wo.id = po.deliver_to_warehouse_id
              JOIN warehouses wa ON wa.id = pa.warehouse_id
             WHERE pa.voided_at IS NULL AND pa.order_no IS NOT NULL
               AND pa.warehouse_id <> po.deliver_to_warehouse_id
             ORDER BY pa.id DESC
             LIMIT 5
            """
        ))).all()
        dest_dev = schemas.ArrivalDestDeviation(
            total=int(stat.total or 0), deviated=int(stat.deviated or 0), unlinked=unlinked,
            samples=[
                schemas.ArrivalDestDeviationRow(
                    arrival_no=r.arrival_no, order_no=r.order_no or "",
                    ordered_to=r.ordered_to or "", arrived_at=r.arrived_at or "",
                    qty=float(_d(r.qty)),
                )
                for r in samples
            ],
        )
    except Exception:  # noqa: BLE001 —— 观察项失败不影响对账结论
        logging.getLogger(__name__).warning("对账观察项 arrival_dest_deviation 计算失败", exc_info=True)
        dest_dev = None


    return dest_dev


async def _reconcile_assets(db: AsyncSession, issues: list[dict]) -> None:
    """⑦ 一物一码资产台账自洽性：命中即向 issues 追加差异行（B5-24 方案 C′ 改口径）。"""
    # B5-24 方案 C′：一物一码真源 = inventory_assets（不再维护数量余额）⇒ 对账 ⑦ 改查
    # 资产台账自洽性（在库件有仓 / 客户仓交付件归属一致 / 外部仓不得挂我方资产）
    for a in await asset_service.asset_ledger_issues(db):
        issues.append({
            "group": "asset_ledger",
            "key": f"资产 {a['asset_code']}（#{a['asset_id']}）",
            "note": f"资产台账不自洽：状态 {a['status']}，所在仓 {a['warehouse_id']}",
        })

    # R-0328：疑似重复待核实条数（独立计数，不混进 issues —— 它不是账不平）


router = APIRouter()


@router.get("/reconcile", response_model=schemas.ReconcileResult, dependencies=[Depends(_READ)])
async def reconcile(
    db: AsyncSession = Depends(get_db),
):
    """账实一致性对账（设计 §4.5 / §3.8 B3）。返回差异行，正常为空。

    本期覆盖：
      ⓪ 业务单据 ↔ 移动单（套装成品到货按设计**跳过**：它本就不该有移动单）
      ① 余额 ↔ 流水（漏记 / 金额漂移 / 快照错位）
      ② 最后一条流水快照 ↔ 余额
      ③④⑤ 累加列 ↔ 明细（`arrived_qty` / `delivered_qty` / `transferred_qty`）
      ⑥ `kit_negative`：我方仓组件余额为负（正常组装不会出现，出现即绕过写入路径）

    ⚠️ **⓪ 组检查全量单据**（2026-11-09 起）。此前有一套「按首张未作废移库单时间排除
    仓库启用前历史单据」的机制（`include_legacy` / `since` / `excluded_legacy`），已删除：
    它本意是排除"从无仓库模块的旧版本升级上来"的历史到货/移交，但首次部署后新库不存在
    这类行；而"先到货、后调拨"是常规业务顺序 ⇒ 分界线一旦冻结，反而会把启用仓库前的
    **正常**到货单静默跳过检查（漏检比噪声更危险）。

    ⚠️ 关联库存行必须用 `IS NOT DISTINCT FROM`：`location_id` 为 NULL（不启用库位的仓）
    用普通 `=` 永远匹配不上，会把整批无库位库存漏检 —— 而「漏检」比「报错」更危险。
    """
    issues: List[dict] = []

    await _reconcile_biz_movement(db, issues)
    await _reconcile_movement_legs(db, issues)
    await _reconcile_return_direction(db, issues)
    await _reconcile_balance_moves(db, issues)
    await _reconcile_balance_snapshot(db, issues)
    await _reconcile_purchase_arrived(db, issues)
    await _reconcile_supply_ordered(db, issues)
    await _reconcile_supply_transferred(db, issues)
    await _reconcile_kit_negative(db, issues)
    dest_dev = await _reconcile_arrival_dest(db, issues)
    await _reconcile_assets(db, issues)
    overlap_pending = await db.scalar(text("""
        SELECT count(*) FROM stock_overlap_reviews WHERE status = 'pending'
    """)) or 0
    return schemas.ReconcileResult(
        ok=not issues, checked_at=_now(), issue_count=len(issues), issues=issues,  # type: ignore[arg-type]
        arrival_dest_deviation=dest_dev, overlap_pending=int(overlap_pending),
    )




