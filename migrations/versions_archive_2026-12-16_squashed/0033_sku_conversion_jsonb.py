"""0032 的 from_arrival_ids 用 JSONB（项目禁用 JSON 类型；P6 schema 守卫）。"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0033_sku_conversion_jsonb"
down_revision: Union[str, None] = "0032_supply_sku_conversions"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column(
        "supply_sku_conversions", "from_arrival_ids",
        type_=postgresql.JSONB(astext_type=sa.Text()),
        postgresql_using="from_arrival_ids::jsonb",
        existing_nullable=True,
    )


def downgrade() -> None:
    op.alter_column(
        "supply_sku_conversions", "from_arrival_ids",
        type_=sa.JSON(),
        postgresql_using="from_arrival_ids::json",
        existing_nullable=True,
    )
