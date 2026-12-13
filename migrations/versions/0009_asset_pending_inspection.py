# -*- coding: utf-8 -*-
"""资产状态加「待检」（R-0291 P3）。

客户退回分两种（用户 2026-12-03 定调）：
- **可用退回** → `in_stock`，可直接再发；
- **待检退回** → `pending_inspection`，必须先检验才能回到可用池。

为什么必须是一个状态而不是标记：待检件**不能被出库/调拨选中**，
若只打标记、状态仍是 in_stock，FIFO 会把它当好的发出去。

Revision ID: 0009_asset_pending_inspection
Revises: 0008_asset_delivery_fields
Create Date: 2026-12-03
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0009_asset_pending_inspection"
down_revision: Union[str, None] = "0008_asset_delivery_fields"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_STATUSES = (
    "'in_stock','in_transit','delivered','consumed','missing','scrapped',"
    "'pending_inspection'"
)


def upgrade() -> None:
    op.execute(sa.text("ALTER TABLE inventory_assets DROP CONSTRAINT IF EXISTS ck_ia_status"))
    op.execute(sa.text(
        f"ALTER TABLE inventory_assets ADD CONSTRAINT ck_ia_status "
        f"CHECK (status IN ({_STATUSES}))"
    ))


def downgrade() -> None:
    op.execute(sa.text("ALTER TABLE inventory_assets DROP CONSTRAINT IF EXISTS ck_ia_status"))
    op.execute(sa.text(
        "ALTER TABLE inventory_assets ADD CONSTRAINT ck_ia_status "
        "CHECK (status IN ('in_stock','in_transit','delivered','consumed','missing','scrapped'))"
    ))
