"""v7 收口：退役供货明细的 `sellable_qty`（清零存量）。

v7 §5.2（2026-12-14）：库存销售并入「从库存到货」，采购自动反推与从库存到货
都累加 `arrived_qty`；旧口径 `sellable_qty`（R-0267 从 arrived_qty 拆出）由库存
预留取代，不再写入 / 读取。代码侧已停写并统一按 `arrived_qty` 展示/导出/计价，
本迁移负责把存量非 0 值清零（幂等：重复执行 0 行）。

- 仅数据清理，**不改表结构**（列保留只读，后续随代码清理移除）；
- `downgrade` 为 no-op：原值不可还原，降级不恢复（列仍在，旧代码可继续读 0）。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0037_retire_sellable_qty"
down_revision: Union[str, None] = "0036_asset_commissioning_binding"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(sa.text(
        "UPDATE supply_items SET sellable_qty = 0 WHERE sellable_qty IS DISTINCT FROM 0"
    ))


def downgrade() -> None:
    # 数据清零不可逆（旧值无业务依据可还原）；保留空实现以保证迁移链可降级。
    pass
