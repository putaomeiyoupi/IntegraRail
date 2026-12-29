"""数量物料「待检量」台账（走查 M-15，2026-12-28）。

新增：
- `stock_balances.pending_qty / pending_amount` —— 余额分「可用 / 待检」两栏：
  可用 = 原 qty/amount（可出库/调拨/组装/预留）；待检 = 客户退回处置选「待检」的
  数量记账物料（已在我方仓、未检验放行，不可被消耗）。检验放行时 pending → 可用。
- `stock_pending_logs` —— 待检量台账流水（append-only），记录每次待检出/入及结存快照。

Revision ID: 0047_pending_inspection_stock
Revises: 0046_print_tpl_is_active
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0047_pending_inspection_stock"
down_revision: Union[str, None] = "0046_print_tpl_is_active"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "stock_balances",
        sa.Column("pending_qty", sa.NUMERIC(18, 4), nullable=False, server_default=sa.text("0")),
    )
    op.add_column(
        "stock_balances",
        sa.Column("pending_amount", sa.NUMERIC(18, 2), nullable=False, server_default=sa.text("0")),
    )
    op.create_table(
        "stock_pending_logs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("warehouse_id", sa.Integer(), nullable=False),
        sa.Column("material_id", sa.Integer(), nullable=False),
        sa.Column("biz_type", sa.String(length=30), nullable=False),
        sa.Column("qty_delta", sa.NUMERIC(18, 4), nullable=False),
        sa.Column("amount_delta", sa.NUMERIC(18, 2), nullable=False),
        sa.Column("unit_cost", sa.NUMERIC(18, 6), nullable=False, server_default=sa.text("0")),
        sa.Column("balance_qty", sa.NUMERIC(18, 4), nullable=False),
        sa.Column("balance_amount", sa.NUMERIC(18, 2), nullable=False),
        sa.Column("doc_type", sa.String(length=20), nullable=True),
        sa.Column("doc_id", sa.Integer(), nullable=True),
        sa.Column("doc_no", sa.String(length=60), nullable=True),
        sa.Column("doc_item_id", sa.Integer(), nullable=True),
        sa.Column("operator_id", sa.Integer(), nullable=True),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.Column("remark", sa.Text(), nullable=True),
        sa.ForeignKeyConstraint(
            ["warehouse_id"], ["warehouses.id"], name="fk_spl_warehouse", ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["material_id"], ["materials.id"], name="fk_spl_material", ondelete="RESTRICT"
        ),
        sa.ForeignKeyConstraint(
            ["operator_id"], ["users.id"], name="fk_spl_operator", ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name="stock_pending_logs_pkey"),
    )
    op.create_index(
        "ix_spl_wh_mat_time", "stock_pending_logs", ["warehouse_id", "material_id", "occurred_at"],
        unique=False,
    )
    op.create_index("ix_spl_doc", "stock_pending_logs", ["doc_type", "doc_id"], unique=False)
    # 审计触发器（test_alembic_migration::test_all_business_tables_have_audit_trigger）：
    # 所有业务表都挂通用审计触发器，漏挂会被守卫直接判红。
    op.execute(
        sa.text(
            "CREATE TRIGGER trg_audit_change AFTER INSERT OR DELETE OR UPDATE "
            "ON stock_pending_logs FOR EACH ROW EXECUTE FUNCTION ssr_audit_change()"
        )
    )


def downgrade() -> None:
    op.drop_table("stock_pending_logs")
    op.drop_column("stock_balances", "pending_amount")
    op.drop_column("stock_balances", "pending_qty")
