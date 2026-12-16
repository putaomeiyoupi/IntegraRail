"""v7 P3：数量记账物料的供货库存预留。

一物一码用“码绑定”当预留；数量物料没有码，必须单独占用可用量，
否则两份供货合同能把同一批库存各承诺一次。

- `stock_reservations`：物料 + 仓库 + 供货明细/到货 + 数量 + 状态；
- 可用量 = `stock_balances.qty` − Σ active 预留；
- 到货创建 active；移交消耗 consumed；到货/移交作废按规则 released/恢复。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0030_stock_reservations"
down_revision: Union[str, None] = "0029_supply_fulfillment_plan"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "stock_reservations",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("material_id", sa.Integer(),
                  sa.ForeignKey("materials.id", name="fk_sr_material", ondelete="RESTRICT"), nullable=False),
        sa.Column("warehouse_id", sa.Integer(),
                  sa.ForeignKey("warehouses.id", name="fk_sr_warehouse", ondelete="RESTRICT"), nullable=False),
        sa.Column("supply_item_id", sa.Integer(),
                  sa.ForeignKey("supply_items.id", name="fk_sr_item", ondelete="CASCADE"), nullable=False),
        sa.Column("supply_shipment_id", sa.Integer(),
                  sa.ForeignKey("supply_shipments.id", name="fk_sr_shipment", ondelete="CASCADE"), nullable=False),
        sa.Column("qty", sa.Numeric(18, 4), nullable=False),
        sa.Column("status", sa.String(20), nullable=False, server_default=sa.text("'active'")),
        sa.Column("consumed_transfer_id", sa.Integer(),
                  sa.ForeignKey("transfer_records.id", name="fk_sr_transfer", ondelete="SET NULL"), nullable=True),
        sa.Column("created_by", sa.Integer(),
                  sa.ForeignKey("users.id", name="fk_sr_created_by", ondelete="SET NULL"), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_sr_material_wh_status", "stock_reservations",
                    ["material_id", "warehouse_id", "status"])
    op.create_index("ix_sr_shipment", "stock_reservations", ["supply_shipment_id"])
    # 每张业务表必须有审计触发器（同一迁移内建）
    op.execute(sa.text("DROP TRIGGER IF EXISTS trg_audit_change ON stock_reservations"))
    op.execute(sa.text(
        "CREATE TRIGGER trg_audit_change AFTER INSERT OR UPDATE OR DELETE ON stock_reservations "
        "FOR EACH ROW EXECUTE FUNCTION ssr_audit_change()"
    ))


def downgrade() -> None:
    op.execute(sa.text("DROP TRIGGER IF EXISTS trg_audit_change ON stock_reservations"))
    op.drop_index("ix_sr_shipment", table_name="stock_reservations")
    op.drop_index("ix_sr_material_wh_status", table_name="stock_reservations")
    op.drop_table("stock_reservations")
