"""0010 删除 PurchaseOrder.status 死列

- PurchaseOrder.status（open/closed）前端早已移除、closed 从未被触发、supply.py 建单写死 "open"，
  属死列（第6项-①）；从 0 新库不再建，存量库 drop。
"""
from alembic import op
import sqlalchemy as sa

revision = "a1e3f5b7c9d2"
down_revision = "9b4c7d2e8f1a"


def upgrade() -> None:
    op.drop_column("purchase_orders", "status")


def downgrade() -> None:
    op.add_column(
        "purchase_orders",
        sa.Column("status", sa.String(20), nullable=True, server_default="open"),
    )
