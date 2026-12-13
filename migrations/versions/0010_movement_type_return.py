# -*- coding: utf-8 -*-
"""移动单类型加「客户退回」（R-0291 P3）。

`ck_wto_movement_type` 原只允许 procurement / delivery / transfer；
退回是「客户仓 → 自有仓」的独立业务动作，必须能落成移动单（否则流水无所依附）。
⚠️ 模型侧 `MOVEMENT_TYPES` 是同一约束的生成源，两边必须同时改（否则 alembic check 报 drift）。

Revision ID: 0010_movement_type_return
Revises: 0009_asset_pending_inspection
Create Date: 2026-12-03
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0010_movement_type_return"
down_revision: Union[str, None] = "0009_asset_pending_inspection"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(sa.text("ALTER TABLE wh_transfer_orders DROP CONSTRAINT IF EXISTS ck_wto_movement_type"))
    op.execute(sa.text(
        "ALTER TABLE wh_transfer_orders ADD CONSTRAINT ck_wto_movement_type "
        "CHECK (movement_type IN ('procurement','delivery','transfer','return'))"
    ))


def downgrade() -> None:
    op.execute(sa.text("ALTER TABLE wh_transfer_orders DROP CONSTRAINT IF EXISTS ck_wto_movement_type"))
    op.execute(sa.text(
        "ALTER TABLE wh_transfer_orders ADD CONSTRAINT ck_wto_movement_type "
        "CHECK (movement_type IN ('procurement','delivery','transfer'))"
    ))
