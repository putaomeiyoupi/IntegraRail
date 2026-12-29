"""库存销售下单的多仓来源分配表（走查 M-12，2026-12-28）。

库存销售下单可选择多个我方仓，每个仓填出库数量（合计必须等于下单数量）。
`supply_shipments.from_warehouse_id` 仍保留（记首个源仓，兼容既有单仓逻辑/展示），
明细行落本表；挂通用审计触发器。

Revision ID: 0048_shipment_stock_sources
Revises: 0047_pending_inspection_stock
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0048_shipment_stock_sources"
down_revision: Union[str, None] = "0047_pending_inspection_stock"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "supply_shipment_stock_sources",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("shipment_id", sa.Integer(), nullable=False),
        sa.Column("warehouse_id", sa.Integer(), nullable=False),
        sa.Column("qty", sa.NUMERIC(14, 4), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        sa.ForeignKeyConstraint(
            ["shipment_id"], ["supply_shipments.id"],
            name="fk_ssss_shipment", ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["warehouse_id"], ["warehouses.id"],
            name="fk_ssss_warehouse", ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name="supply_shipment_stock_sources_pkey"),
        sa.UniqueConstraint("shipment_id", "warehouse_id", name="uq_ssss_ship_wh"),
    )
    op.create_index(
        "ix_supply_shipment_stock_sources_shipment_id",
        "supply_shipment_stock_sources", ["shipment_id"], unique=False,
    )
    op.create_index(
        "ix_supply_shipment_stock_sources_warehouse_id",
        "supply_shipment_stock_sources", ["warehouse_id"], unique=False,
    )
    op.execute(
        sa.text(
            "CREATE TRIGGER trg_audit_change AFTER INSERT OR DELETE OR UPDATE "
            "ON supply_shipment_stock_sources FOR EACH ROW EXECUTE FUNCTION ssr_audit_change()"
        )
    )


def downgrade() -> None:
    op.drop_table("supply_shipment_stock_sources")
