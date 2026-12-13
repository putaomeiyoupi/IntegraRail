"""供需匹配：已移交数量（v4 批 4 补齐 §4.2）

移交过账时按 match 回填；`transferred_qty >= fulfilled_qty` → status='transferred'。
库存销售无 match，不回填。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f3b6c9d2a754"
down_revision: Union[str, None] = "e2a5b8c3f641"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(sa.text(
        "ALTER TABLE supply_demand_matches ADD COLUMN IF NOT EXISTS transferred_qty "
        "NUMERIC(14,4) NOT NULL DEFAULT 0"
    ))


def downgrade() -> None:
    op.execute(sa.text("ALTER TABLE supply_demand_matches DROP COLUMN IF EXISTS transferred_qty"))
