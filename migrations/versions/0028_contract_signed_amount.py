"""合同「初始签订金额」基线（供货 / 采购都加）。

背景（2026-12-14，使用者定调）：合同金额目前完全由当前清单实时算出来，清单一改
（数量调整、归属调整）就看不出「当初签了多少、现在执行到多少」。因此加一个**只写一次**
的基线列 `signed_amount`：创建合同时写入，之后任何清单变化都不改它。

- 存量回填 = 迁移当时的清单金额（Σ 计划量 × 单价 ×(1+税率)，HALF_UP 2 位），
  这是能拿到的最接近「签订时」的值；不追求还原历史（历史已被改过就无从还原）。
- 执行金额仍由清单实时计算（`total_amount`，读侧派生），两者并列展示。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0028_contract_signed_amount"
down_revision: Union[str, None] = "0027_project_contract_optional"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_BACKFILL = """
UPDATE {table} c
SET signed_amount = ROUND(COALESCE((
    SELECT SUM(i.planned_qty * i.unit_price * (1 + i.tax_rate))
    FROM {items} i
    WHERE i.contract_id = c.id AND i.deleted_at IS NULL
), 0), 2)
"""


def upgrade() -> None:
    for table, items in (
        ("supply_contracts", "supply_items"),
        ("purchase_contracts", "purchase_items"),
    ):
        op.add_column(
            table,
            sa.Column("signed_amount", sa.Numeric(18, 2), nullable=False, server_default="0"),
        )
        op.execute(_BACKFILL.format(table=table, items=items))


def downgrade() -> None:
    for table in ("purchase_contracts", "supply_contracts"):
        op.drop_column(table, "signed_amount")
