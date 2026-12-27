"""supply_sku_conversions.from_arrival_split（B3-04，2026-12-27）。

SKU 转换作废时按「逐张来源到货的扣减额」回补（此前全部加回 from_arrival_ids[0]，
改写各到货单 qty 分布）。新列记录 `[[arrival_id, qty_str], ...]`；存量行为 NULL，
作废时回退旧行为。

Revision ID: 0045_sku_conv_arrival_split
Revises: 0044_mcp_read_audit_tool_wp7
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0045_sku_conv_arrival_split"
down_revision: Union[str, None] = "0044_mcp_read_audit_tool_wp7"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "supply_sku_conversions",
        sa.Column("from_arrival_split", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("supply_sku_conversions", "from_arrival_split")
