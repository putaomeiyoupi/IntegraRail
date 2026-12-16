"""供货下单「履约方式」三态（v7 P1）。

v7 把供货下单从“必须选采购/库存”改成：可以先建需求，再定履约方式。
- pending  待定：不能到货、不能移交；
- purchase 采购同物料：必须选同物料采购明细（联动采购下单）；
- stock    库存销售：并入“从库存到货”（本阶段保留原 stock 语义，P2 再接库存实物）。

落到 `supply_shipments.fulfillment_plan`（仅 kind=order 有值）；到货行为 NULL。
存量回填：有联动采购 → purchase；fulfillment=stock → stock；其余 → pending。
⚠️ 只在订单上回填；历史到货行保持 NULL，按“历史数据”只读处理。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0029_supply_fulfillment_plan"
down_revision: Union[str, None] = "0028_contract_signed_amount"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "supply_shipments",
        sa.Column("fulfillment_plan", sa.String(20), nullable=True),
    )
    op.execute("""
        UPDATE supply_shipments s
        SET fulfillment_plan = CASE
            WHEN s.kind <> 'order' THEN NULL
            WHEN EXISTS (
                SELECT 1 FROM purchase_orders po
                WHERE po.supply_shipment_id = s.id AND po.voided_at IS NULL
            ) THEN 'purchase'
            WHEN s.fulfillment = 'stock' THEN 'stock'
            ELSE 'pending'
        END
    """)


def downgrade() -> None:
    op.drop_column("supply_shipments", "fulfillment_plan")
