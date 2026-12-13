"""供货下单不再要求「发货仓 + 收货地址」（v4 批 3）

v4 §1.2 / §9：目的仓就是收货地，地址簿退出采购/供货/移交业务链，地址写备注。
旧 CHECK `ck_ss_place_by_kind` 要求 `kind='order'` 必须同时有 `from_warehouse_id`
与 `delivery_address`，会挡住「采购供货只选目的仓」的新表单，故删除。

列本身暂留（历史单据快照）；批 4 清库重建后可另行清理。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "e2a5b8c3f641"
down_revision: Union[str, None] = "d1f4a7b2e539"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(sa.text("ALTER TABLE supply_shipments DROP CONSTRAINT IF EXISTS ck_ss_place_by_kind"))
    op.execute(sa.text("ALTER TABLE transfer_records DROP CONSTRAINT IF EXISTS ck_tr_one_target"))
    op.execute(sa.text("ALTER TABLE transfer_records DROP CONSTRAINT IF EXISTS ck_tr_display_external"))


def downgrade() -> None:
    op.execute(sa.text("""
        ALTER TABLE supply_shipments ADD CONSTRAINT ck_ss_place_by_kind
        CHECK (kind <> 'order' OR (from_warehouse_id IS NOT NULL AND delivery_address IS NOT NULL))
    """))
    op.execute(sa.text("""
        ALTER TABLE transfer_records ADD CONSTRAINT ck_tr_one_target
        CHECK ((to_customer_address_id IS NOT NULL AND to_warehouse_id IS NULL)
            OR (to_customer_address_id IS NULL AND to_warehouse_id IS NOT NULL))
    """))
    op.execute(sa.text("""
        ALTER TABLE transfer_records ADD CONSTRAINT ck_tr_display_external
        CHECK ((to_warehouse_id IS NOT NULL AND to_display IS NULL)
            OR (to_customer_address_id IS NOT NULL))
    """))
