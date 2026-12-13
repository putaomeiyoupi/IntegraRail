"""supply_demand_matches 加下单项列（手工匹配以下单项为对象）

手工供需匹配从「明细级」升级为「下单项级」：
- supply_shipment_id：供货下单（SupplyShipment kind=order）的 id，可空（存量明细级匹配为 NULL）
- purchase_order_id：采购下单（PurchaseOrder）的 id，可空

存量 3 条联动匹配按 note 中的单号回填（note 形如
「联动自供货下单 SO-001 / 物资 xxx，系统自动生成（采购单 PO-001）」），
使历史匹配也能展示下单项信息。

Revision ID: 5c9d3f8a2b1e
Revises: 4b8e2f7c1a3d
Create Date: 2026-08-21 03:45:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '5c9d3f8a2b1e'
down_revision: Union[str, None] = '4b8e2f7c1a3d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column('supply_demand_matches', sa.Column('supply_shipment_id', sa.Integer(), nullable=True))
    op.add_column('supply_demand_matches', sa.Column('purchase_order_id', sa.Integer(), nullable=True))
    op.create_index('ix_supply_demand_matches_supply_shipment_id', 'supply_demand_matches', ['supply_shipment_id'])
    op.create_index('ix_supply_demand_matches_purchase_order_id', 'supply_demand_matches', ['purchase_order_id'])
    # 存量回填：note 中含「联动自供货下单 SO-xxx」→ supply_shipment_id；「采购单 PO-xxx」→ purchase_order_id。
    op.execute(
        """
        UPDATE supply_demand_matches sm
        SET supply_shipment_id = ss.id
        FROM supply_shipments ss
        WHERE sm.supply_shipment_id IS NULL
          AND ss.kind = 'order'
          AND sm.note LIKE '%联动自供货下单%'
          AND sm.note LIKE '%' || ss.shipment_no || '%'
        """
    )
    op.execute(
        """
        UPDATE supply_demand_matches sm
        SET purchase_order_id = po.id
        FROM purchase_orders po
        WHERE sm.purchase_order_id IS NULL
          AND sm.note LIKE '%采购单%'
          AND sm.note LIKE '%' || po.order_no || '%'
        """
    )


def downgrade() -> None:
    op.drop_index('ix_supply_demand_matches_purchase_order_id', table_name='supply_demand_matches')
    op.drop_index('ix_supply_demand_matches_supply_shipment_id', table_name='supply_demand_matches')
    op.drop_column('supply_demand_matches', 'purchase_order_id')
    op.drop_column('supply_demand_matches', 'supply_shipment_id')
