"""v7 P5：删除组件采购遗留列（无生产数据，直接收敛）。

- purchase_orders.procurement_mode（'whole'/'component'）
- purchase_orders.component_qty_per（组件每套用量快照）
联动采购已只允许同物料，组件换算/反推不再需要这两列。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0035_drop_po_component_fields"
down_revision: Union[str, None] = "0034_assembly_is_conversion"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.drop_constraint("ck_purchase_orders_procurement_mode", "purchase_orders", type_="check")
    op.drop_constraint("ck_po_component_qty_per_positive", "purchase_orders", type_="check")
    op.drop_column("purchase_orders", "component_qty_per")
    op.drop_column("purchase_orders", "procurement_mode")


def downgrade() -> None:
    op.add_column("purchase_orders", sa.Column(
        "procurement_mode", sa.String(16), nullable=False, server_default=sa.text("'whole'"),
    ))
    op.add_column("purchase_orders", sa.Column(
        "component_qty_per", sa.Numeric(14, 4), nullable=True,
    ))
    op.create_check_constraint(
        "ck_purchase_orders_procurement_mode", "purchase_orders",
        "procurement_mode IN ('whole','component')",
    )
    op.create_check_constraint(
        "ck_po_component_qty_per_positive", "purchase_orders",
        "component_qty_per IS NULL OR component_qty_per > 0",
    )
