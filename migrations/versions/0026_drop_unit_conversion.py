"""统一单位模型（终局 A）：删除采购侧「交易单位 + 折算率 + 到货库存快照」。

决策（2026-12-13，用户定调）：**采购、供货、仓储、实物码一律以物料码的
`materials.unit` 为唯一单位**；单据行单位不再独立设定，也不再保留第二套数量。

因此 0024 引入的 `purchase_items.stock_qty_per_purchase_unit` 与
`purchase_arrivals.stock_qty` 失去语义（后者恒等于 `qty`），本迁移删除它们：
- `stock_qty` 是「第二套数量真源」的最后残留，留着迟早有人按它记账；
- 折算率（8 位小数）也不再需要，避免 UI/导入/批量调整继续暴露一个已废弃的口径。

存量核对：开发库中两列均无脏数据（stock_qty 全部 = qty、折算率全部 = 1），
故直接删除无需回填。downgrade 可恢复列并回填（仅供回滚演练）。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0026_drop_unit_conversion"
down_revision: Union[str, None] = "0025_arrival_stock_qty_strict"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_CK_ITEM = "ck_purchase_items_stock_qty_per_purchase_unit_positive"
_CK_ARR = "ck_purchase_arrivals_stock_qty_positive"


def upgrade() -> None:
    op.drop_constraint(_CK_ARR, "purchase_arrivals", type_="check")
    op.drop_column("purchase_arrivals", "stock_qty")
    op.drop_constraint(_CK_ITEM, "purchase_items", type_="check")
    op.drop_column("purchase_items", "stock_qty_per_purchase_unit")


def downgrade() -> None:
    op.add_column(
        "purchase_items",
        sa.Column("stock_qty_per_purchase_unit", sa.Numeric(14, 8), nullable=False, server_default="1"),
    )
    op.create_check_constraint(_CK_ITEM, "purchase_items", "stock_qty_per_purchase_unit > 0")
    # 先加列并回填，再上 CHECK —— 顺序反了会在有空值/0 时失败。
    op.add_column(
        "purchase_arrivals",
        sa.Column("stock_qty", sa.Numeric(14, 4), nullable=False, server_default="0"),
    )
    op.execute("UPDATE purchase_arrivals SET stock_qty = qty")
    op.create_check_constraint(_CK_ARR, "purchase_arrivals", "stock_qty > 0")
