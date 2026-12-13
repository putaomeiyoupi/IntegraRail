"""0022 尾差补差列 + 对账审计表（A-1 形态 2，2026-08-31）

- supply_items / purchase_items 新增 rounding_adj numeric(14,2) NOT NULL DEFAULT 0：
  合同总额 = round(Σ精确,2)（HALF_UP）与 Σ(line_amount) 的尾差 ±0.01 落库到末行，
  展示金额 = line_amount + rounding_adj（GENERATED 列不可写，故补到独立列）。
- rounding_adjustments 审计表：每次对账动作的补差位置与金额（append-only）。
- 幂等回填：既有合同 rounding_adj 保持 0（开发数据可弃、不迁移历史，
  用户 2026-08-31 已确认）；下次任何写路径触发 reconcile_rounding 后自然对齐。
- 表已注册进 app/seed.py::_RESET_TABLES（created_by FK→users，须在 users 之前清空）。
"""
from alembic import op
import sqlalchemy as sa

revision = "c9d8e7f6a5b4"
down_revision = "f6e5d4c3b2a1"  # 0021 permission_templates
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "supply_items",
        sa.Column("rounding_adj", sa.Numeric(14, 2), nullable=False, server_default="0"),
    )
    op.add_column(
        "purchase_items",
        sa.Column("rounding_adj", sa.Numeric(14, 2), nullable=False, server_default="0"),
    )
    op.create_table(
        "rounding_adjustments",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("owner_type", sa.String(20), nullable=False),
        sa.Column("owner_id", sa.Integer(), nullable=False),
        sa.Column("line_table", sa.String(30), nullable=False),
        sa.Column("line_id", sa.Integer(), nullable=False),
        sa.Column("total_amount", sa.Numeric(14, 2), nullable=False),
        sa.Column("lines_sum", sa.Numeric(14, 2), nullable=False),
        sa.Column("diff", sa.Numeric(14, 2), nullable=False),
        sa.Column("adjusted_amount", sa.Numeric(14, 2), nullable=False),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.CheckConstraint("owner_type IN ('supply', 'purchase')", name="ck_ra_type"),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.id"], name="fk_rounding_adjustments_created_by_users"
        ),
    )
    op.create_index("ix_rounding_adjustments_owner", "rounding_adjustments", ["owner_type", "owner_id"])


def downgrade() -> None:
    op.drop_index("ix_rounding_adjustments_owner", table_name="rounding_adjustments")
    op.drop_table("rounding_adjustments")
    op.drop_column("purchase_items", "rounding_adj")
    op.drop_column("supply_items", "rounding_adj")
