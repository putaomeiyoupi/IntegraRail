"""0026 供货收款单增加归属明细字段（2026-09-03）

复刻采购付款单的 purchase_item_id 逻辑到供货收款单：
- supply_collections.supply_item_id (Optional[int], FK→supply_items.id CASCADE, index=True)
- 支持按指定明细收款，不指定时按比例分摊
- supply_collection_guard 增加明细级超额校验（行锁保障并发安全）
"""
from alembic import op
import sqlalchemy as sa


revision = "e1f2a3b4c5d6"
down_revision = "b0cab51822fa"  # 0026 挂在 b0cab51822fa 之后
branch_labels = None
depends_on = None


def upgrade():
    # 添加 supply_item_id 列到 supply_collections 表
    op.add_column('supply_collections',
        sa.Column('supply_item_id', sa.Integer(), nullable=True, index=True)
    )
    
    # 添加外键约束（CASCADE 删除明细时自动删除关联收款记录）
    op.create_foreign_key(
        'fk_supply_collections_supply_item_id',
        'supply_collections', 'supply_items',
        ['supply_item_id'], ['id'],
        ondelete='CASCADE'
    )


def downgrade():
    # 删除外键约束
    op.drop_constraint('fk_supply_collections_supply_item_id', 'supply_collections', type_='foreignkey')
    
    # 删除 supply_item_id 列
    op.drop_column('supply_collections', 'supply_item_id')