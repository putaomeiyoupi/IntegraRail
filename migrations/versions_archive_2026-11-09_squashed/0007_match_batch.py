"""supply_demand_matches 加 batch_id 批次列

母项语义（一次 1 供货 + N 采购）支持：一次提交生成的多条匹配共享 batch_id，
供货侧未匹配量按批次去重扣减（同批多条匹配的 supply_qty 只算一次），
避免母项多条匹配重复消耗供货下单项的未匹配量。

Revision ID: 7a2e5f8b3c4d
Revises: 6d1e4a9c3b2f
Create Date: 2026-08-21 05:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '7a2e5f8b3c4d'
down_revision: Union[str, None] = '6d1e4a9c3b2f'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('supply_demand_matches', sa.Column('batch_id', sa.Integer(), nullable=True))
    op.create_index('ix_supply_demand_matches_batch_id', 'supply_demand_matches', ['batch_id'])


def downgrade() -> None:
    op.drop_index('ix_supply_demand_matches_batch_id', table_name='supply_demand_matches')
    op.drop_column('supply_demand_matches', 'batch_id')
