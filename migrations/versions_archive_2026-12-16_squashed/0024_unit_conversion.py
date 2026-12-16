"""采购单位折算与到货库存数量快照。"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0024_unit_conversion"
down_revision: Union[str, None] = "0023_pn_contract_sync"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "purchase_items",
        sa.Column("stock_qty_per_purchase_unit", sa.Numeric(14, 8), nullable=False, server_default="1"),
    )
    op.add_column(
        "purchase_arrivals",
        sa.Column("stock_qty", sa.Numeric(14, 4), nullable=False, server_default="0"),
    )
    op.create_check_constraint(
        "ck_purchase_items_stock_qty_per_purchase_unit_positive",
        "purchase_items",
        "stock_qty_per_purchase_unit > 0",
    )
    # Existing records were posted 1:1; preserve their historical inventory quantity.
    op.execute("UPDATE purchase_arrivals SET stock_qty = qty WHERE stock_qty = 0")


def downgrade() -> None:
    op.drop_column("purchase_arrivals", "stock_qty")
    op.drop_column("purchase_items", "stock_qty_per_purchase_unit")
