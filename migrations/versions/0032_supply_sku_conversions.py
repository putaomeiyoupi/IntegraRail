"""v7 P4：同合同 SKU 转换记录。"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0032_supply_sku_conversions"
down_revision: Union[str, None] = "0031_audit_stock_reservations"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "supply_sku_conversions",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("contract_id", sa.Integer(),
                  sa.ForeignKey("supply_contracts.id", name="fk_sku_conv_contract", ondelete="CASCADE"),
                  nullable=False),
        sa.Column("assembly_order_id", sa.Integer(),
                  sa.ForeignKey("assembly_orders.id", name="fk_sku_conv_assembly", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("from_item_id", sa.Integer(),
                  sa.ForeignKey("supply_items.id", name="fk_sku_conv_from", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("to_item_id", sa.Integer(),
                  sa.ForeignKey("supply_items.id", name="fk_sku_conv_to", ondelete="RESTRICT"),
                  nullable=False),
        sa.Column("from_qty", sa.Numeric(18, 4), nullable=False),
        sa.Column("to_qty", sa.Numeric(18, 4), nullable=False),
        sa.Column("from_arrival_ids", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("to_arrival_id", sa.Integer(),
                  sa.ForeignKey("supply_shipments.id", name="fk_sku_conv_arrival", ondelete="SET NULL"),
                  nullable=True),
        sa.Column("status", sa.String(20), nullable=False, server_default=sa.text("'completed'")),
        sa.Column("created_by", sa.Integer(),
                  sa.ForeignKey("users.id", name="fk_sku_conv_user", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("voided_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_sku_conv_contract", "supply_sku_conversions", ["contract_id"])
    op.execute(sa.text("DROP TRIGGER IF EXISTS trg_audit_change ON supply_sku_conversions"))
    op.execute(sa.text(
        "CREATE TRIGGER trg_audit_change AFTER INSERT OR UPDATE OR DELETE ON supply_sku_conversions "
        "FOR EACH ROW EXECUTE FUNCTION ssr_audit_change()"
    ))


def downgrade() -> None:
    op.execute(sa.text("DROP TRIGGER IF EXISTS trg_audit_change ON supply_sku_conversions"))
    op.drop_index("ix_sku_conv_contract", table_name="supply_sku_conversions")
    op.drop_table("supply_sku_conversions")
