"""supply_demand_matches 加 supply_qty / purchase_qty 双数量列

供需匹配数量语义升级：手工下单项级匹配时，供货数量与采购数量各自录入、各自落库，
互不约束（不要求相等、不按小值匹配）。未匹配量按各自数量扣减。
matched_qty 保留为兼容列（写入 = min(两者)），供到货联动 / 明细级 guard / 旧测试等
既有逻辑继续工作；存量匹配双列回填为 matched_qty（联动/自动匹配本就两列相等）。

Revision ID: 6d1e4a9c3b2f
Revises: 5c9d3f8a2b1e
Create Date: 2026-08-21 04:15:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '6d1e4a9c3b2f'
down_revision: Union[str, None] = '5c9d3f8a2b1e'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('supply_demand_matches', sa.Column('supply_qty', sa.Numeric(14, 4), nullable=True))
    op.add_column('supply_demand_matches', sa.Column('purchase_qty', sa.Numeric(14, 4), nullable=True))
    # 存量回填：双列 = matched_qty（历史匹配均按单数量建模，两列等量）
    op.execute("UPDATE supply_demand_matches SET supply_qty = matched_qty, purchase_qty = matched_qty WHERE supply_qty IS NULL")


def downgrade() -> None:
    op.drop_column('supply_demand_matches', 'purchase_qty')
    op.drop_column('supply_demand_matches', 'supply_qty')
