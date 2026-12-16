"""物资参考价三列（R-0326 / 方案 v2.1 §5）

参考价是**只读缓存**，不参与任何记账：
- `ref_price_base`：近 N 天到货的不含税加权单价
- `ref_price`：含税展示价（= base × (1 + 税率)）
- `ref_price_at`：上次刷新时间

窗口天数走 `app_settings.material.ref_price_window_days`（默认 90），不加列。
"""
from alembic import op
import sqlalchemy as sa

revision = "0019_material_ref_price"
down_revision = "0018_audit_triggers_asset_seq"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 幂等：重复执行不报错（项目纪律）
    op.execute(sa.text("ALTER TABLE materials ADD COLUMN IF NOT EXISTS ref_price NUMERIC(14, 4)"))
    op.execute(sa.text("ALTER TABLE materials ADD COLUMN IF NOT EXISTS ref_price_base NUMERIC(14, 4)"))
    op.execute(sa.text("ALTER TABLE materials ADD COLUMN IF NOT EXISTS ref_price_at TIMESTAMPTZ"))


def downgrade() -> None:
    op.execute(sa.text("ALTER TABLE materials DROP COLUMN IF EXISTS ref_price_at"))
    op.execute(sa.text("ALTER TABLE materials DROP COLUMN IF EXISTS ref_price_base"))
    op.execute(sa.text("ALTER TABLE materials DROP COLUMN IF EXISTS ref_price"))
