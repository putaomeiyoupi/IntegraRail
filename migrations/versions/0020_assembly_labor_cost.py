"""组装单加工费（R-0329 / 方案 v2.1 §9.1）

成品成本 = Σ组件成本 + 加工费。
加工费是「组装这件事本身花的钱」（人工、外协），不是库存进价 —— 但它必须计入成品成本，
否则成品账面成本永远等于零件之和，装一台亏一台也看不出来。
"""
from alembic import op
import sqlalchemy as sa

revision = "0020_assembly_labor_cost"
down_revision = "0019_material_ref_price"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(sa.text(
        "ALTER TABLE assembly_orders ADD COLUMN IF NOT EXISTS labor_cost "
        "NUMERIC(14, 4) NOT NULL DEFAULT 0"
    ))
    op.execute(sa.text(
        "ALTER TABLE assembly_orders ADD COLUMN IF NOT EXISTS labor_note VARCHAR(200)"
    ))


def downgrade() -> None:
    op.execute(sa.text("ALTER TABLE assembly_orders DROP COLUMN IF EXISTS labor_note"))
    op.execute(sa.text("ALTER TABLE assembly_orders DROP COLUMN IF EXISTS labor_cost"))
