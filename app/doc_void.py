"""单据级作废（R-0239）—— 8 张单据表共用的语义与两个原语。

作废 ≠ 删除（两套独立机制，别互相替代）
----------------------------------------
| | 删除 | 作废 |
|---|---|---|
| 行 | 物理消失 | **保留**，`voided_at` 置位 |
| 单号 | `release_no` → `recycled`，下次分配复用 | `void_no` → `voided`，**永久占位**（B3） |
| 已打印 | 禁止（`ssr_block_printed_delete` 触发器兜底） | **允许** —— 纸已外发才更需要解释「这张不算数」 |
| 业务含义 | 录错了、当作没发生 | 业务撤销：单据开错/对方取消 |

三条铁律
--------
1. **必须回退累加列**。作废的业务含义是「这张单从未生效」；只置标记不回退，
   `arrived_qty` / `paid_amount` 会永久虚高，后续移交、计价、收付款上限全部按虚高
   余额计算。这类偏差**没有任何读数能发现** —— 列与源表聚合仍然自洽，只是两者一起错。
   ⇒ 金额侧回退会自动经 `amount_events` 的差分触发器记一笔负差分，telescoping
   恒等式（backfill+ΣΔ==列）照旧成立，不需要应用层补账。
2. **幂等，且幂等要覆盖回退**。重复调用必须返回「早已作废」而**不再回退一次**；
   否则两次作废会把数量减两遍。`mark_voided()` 的返回值就是给调用方做这个分支的。
3. **下游必须先作废**。作废是逆序操作：上游单据被下游引用时拒绝，而不是级联
   —— 级联会把「谁先谁后」的判断从业务方夺走，且一次点错会连锁作废一串单据。

为什么原语放在这里而不是各 router 各写一份
------------------------------------------
回退金额/数量、置位、编号状态转移这三件事在 8 张表上是逐字相同的；差异只在
「下游守卫查哪张表」。把共性抽出来，表级端点只剩守卫 + 一次 `revert_accum` +
一次 `mark_voided`，改口径时不用改 8 遍。
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from . import numbering_alloc

# 允许回退的 (表, 列) -> 小数位。**白名单写死**：SQL 里的表名/列名只从这张表取，
# 不接受调用方自由拼接（否则 revert_accum 就是个注入点）。
# 新增可作废单据时在这里加一行，`revert_accum` 会对未登记的 (表, 列) 直接抛错。
REVERTIBLE: dict[tuple[str, str], int] = {
    ("supply_items", "delivered_qty"): 4,
    ("supply_items", "arrived_qty"): 4,
    ("supply_items", "sellable_qty"): 4,
    ("supply_items", "transferred_qty"): 4,
    ("supply_items", "priced_qty"): 4,
    ("supply_items", "received_amount"): 2,
    ("purchase_items", "ordered_qty"): 4,
    ("purchase_items", "arrived_qty"): 4,
    ("purchase_items", "priced_qty"): 4,
    ("purchase_items", "paid_amount"): 2,
}


async def revert_accum(
    db: AsyncSession, *, table: str, column: str, item_id: int, delta, label: str
) -> None:
    """把单据生效时累加到明细上的值**反向扣回**。

    `WHERE 列 >= 值` 是防御而非装饰：并发下若另一事务已把列扣到不足，`rowcount == 0`
    时**报 409**，而不是静默跳过 —— 静默跳过会留下「单据已作废、数量没扣」的半截状态，
    而这种状态恰好是 `check_qty_invariants` 也发现不了的一类（列偏大、源表也偏大）。
    """
    scale = REVERTIBLE.get((table, column))
    if scale is None:
        raise RuntimeError(f"revert_accum 未登记的表/列：{table}.{column}")
    res = await db.execute(
        text(
            f"UPDATE {table} SET {column} = round(CAST({column} - :d AS NUMERIC), {scale}) "
            f"WHERE id = :iid AND {column} >= :d"
        ),
        {"d": delta, "iid": item_id},
    )
    if not res.rowcount:  # type: ignore[attr-defined]  # SQLAlchemy 的 Result 未标 rowcount（实际是 CursorResult）
        raise HTTPException(
            status_code=409,
            detail=f"{label}回退失败：{table}.{column} 当前值不足 {delta}"
                   f"（可能已被并发修改），请刷新后重试",
        )


async def revert_amount_shares(
    db: AsyncSession, rows, *, table: str, column: str, label: str
) -> None:
    """金额侧回退：按**分摊明细逐行**扣回。

    与数量侧的关键区别：一笔收/付款会按比例分摊到多条明细（`*_shares` 表），
    把整笔减到单条明细上会**算错行**（哪怕总额对得上，单行余额也已经错了）。
    `rows` 是 `(item_id, amount)` 序列；`amount` 为该行实际分到的份额。

    ⚠️ 调用方必须处理「shares 为空」的历史单（2026-10-18 分摊表落库前的数据，
    见 R-0234）：能确定归属明细 ⇒ 退回整笔；确定不了 ⇒ 拒绝作废，不要猜。
    """
    for item_id, amount in rows:
        await revert_accum(
            db, table=table, column=column, item_id=item_id, delta=amount, label=label,
        )


async def mark_voided(
    db: AsyncSession,
    row,
    rendered_no: Optional[str],
    *,
    reason: Optional[str] = None,
    actor_id: Optional[int] = None,
) -> bool:
    """置 `voided_at` + `void_reason`/`voided_by`，并把单号在登记表里转成 `voided`。

    返回本次是否真的发生了作废。

    幂等契约（两条都在这一处兜住，别在 8 个端点里各写一遍）：
    1. 已作废 ⇒ 返回 **False**，调用方据此**跳过累加列回退**（否则重复减两次）；
    2. 已作废 ⇒ **不覆盖** `void_reason`/`voided_by`。作废是终态（B3），
       第二次调用带了不同原因也不能改历史 —— 「为什么作废」必须是第一次那个人那句话，
       否则作废簿会变成可被后来者改写的记录，审计价值归零。

    `reason`/`actor_id` 允许为空（0104 之前的存量作废行就是空），**必填在接口层强制**
    （schema `min_length=1`）—— 原语保持通用，测试与运维补数据可直接调用。
    """
    if row.voided_at is not None:
        return False
    row.voided_at = datetime.now(timezone.utc)
    row.void_reason = (reason or None)
    row.voided_by = actor_id
    if rendered_no:
        await numbering_alloc.void_no(db, rendered_no)
    return True
