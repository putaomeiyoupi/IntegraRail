"""0015 业务子单据 created_by 溯源（T1 收口）

- 给 5 张业务子单据加操作人列 created_by（INTEGER 可空，无 FK），与既有流水表
  （supply_shipments / transfer_records / supply_collections）口径完全一致：
  model 侧用 ``Integer, default=None, index=True``（无外键），故此处也不建 FK，
  避免 model 元数据与迁移漂移（alembic check 一致）。
- 覆盖表：supply_items / purchase_items / purchase_arrivals /
  purchase_orders / purchase_payments。
- 与 init_db 的裸 DDL 块（app/database.py「流水表：操作人列」）双路同步：
  迁移库走本文件，create_all / 历史自愈库走 init_db 的 ADD COLUMN IF NOT EXISTS。
- 可空：存量历史行留 NULL，无需回填，对线上库零风险。
"""
from alembic import op
import sqlalchemy as sa


revision = "f6a8b0c2d4e5"
down_revision = "e5f7a9b1c3d4"
branch_labels = None
depends_on = None

_TARGETS = (
    "supply_items",
    "purchase_items",
    "purchase_arrivals",
    "purchase_orders",
    "purchase_payments",
)


def upgrade() -> None:
    for _t in _TARGETS:
        op.add_column(_t, sa.Column("created_by", sa.Integer(), nullable=True))
    for _t in _TARGETS:
        op.create_index(op.f(f"ix_{_t}_created_by"), _t, ["created_by"], unique=False)


def downgrade() -> None:
    for _t in reversed(_TARGETS):
        op.drop_index(op.f(f"ix_{_t}_created_by"), table_name=_t)
    for _t in reversed(_TARGETS):
        op.drop_column(_t, "created_by")
