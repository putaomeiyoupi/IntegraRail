"""v7 P4：组装单标记「同合同转换」，打印/列表复用 AS- 单号时显示“转换单”。"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0034_assembly_is_conversion"
down_revision: Union[str, None] = "0033_sku_conversion_jsonb"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("assembly_orders", sa.Column(
        "is_conversion", sa.Boolean(), nullable=False, server_default=sa.text("false"),
    ))


def downgrade() -> None:
    op.drop_column("assembly_orders", "is_conversion")
