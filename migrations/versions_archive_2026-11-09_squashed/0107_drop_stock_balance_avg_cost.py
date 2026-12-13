"""0107 删除 stock_balances.avg_cost（均价改为派生 = amount / qty）（2026-11-06）

为什么删这一列
--------------
0106 里 `avg_cost` 是**派生值的第二份存储**：

1. 计价从不用它 —— `_apply_out()` 出库计价一直是 `amount / qty` 现算，
   `avg_cost` 只被展示（库存列表、概览）和「清仓后保留一个显示值」；
2. 代价是 **8 处赋值点**必须同步（入库/出库/调拨/盘点 × 建单/过账/作废），
   任一处漏写就出现「均价与金额不符」，而且不报错、只能靠人肉比对；
3. 而且它先把均价 `round(…, 6)` 存下来，下次再乘数量，本身就是一个**尾差来源**。

⇒ 删列，读取一律走 `app/routers/warehouse.py::_avg_cost(bal)`（qty=0 时返回 0）。
`wh_stocktake_items.book_avg_cost` **保留不动**：它是盘点启动时的**历史快照**，
不是当前值的副本，属于「当时的事实」。

幂等
----
`DROP COLUMN IF EXISTS`：重放安全。降级按当前余额回填近似值（数量为 0 的留 0），
属于**有损恢复**——均价是派生值，重建后与删除前可能存在舍入差异，这是可接受的。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d4e18c6f2a95"
down_revision: Union[str, None] = "b7d2e9f4a163"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(sa.text("ALTER TABLE stock_balances DROP COLUMN IF EXISTS avg_cost"))


def downgrade() -> None:
    op.execute(sa.text(
        "ALTER TABLE stock_balances ADD COLUMN IF NOT EXISTS avg_cost "
        "NUMERIC(18, 6) NOT NULL DEFAULT 0"
    ))
    # 回填：按余额反算（有损但可解释）。清仓行为 0，与派生口径一致。
    op.execute(sa.text(
        "UPDATE stock_balances SET avg_cost = ROUND(amount / NULLIF(qty, 0), 6) "
        "WHERE qty <> 0 AND amount <> 0"
    ))
    op.execute(sa.text("UPDATE stock_balances SET avg_cost = 0 WHERE qty = 0"))
