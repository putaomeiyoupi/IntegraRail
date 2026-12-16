# -*- coding: utf-8 -*-
"""资产状态列宽 16 → 24（R-0291 P3）。

`pending_inspection` 共 18 字符，而 `inventory_assets.status` 只有 VARCHAR(16)
⇒ 写入直接 sqlstate 22001（被 422 掩码成「输入数据超出字段允许范围」）。
0009 只放开了 CHECK 枚举，漏了列宽 —— 这里补上。
⚠️ 模型 `status` 的 String(16) 同步改 24，否则 alembic check 报 drift。

Revision ID: 0011_asset_status_width
Revises: 0010_movement_type_return
Create Date: 2026-12-03
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0011_asset_status_width"
down_revision: Union[str, None] = "0010_movement_type_return"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(sa.text(
        "ALTER TABLE inventory_assets ALTER COLUMN status TYPE VARCHAR(24)"
    ))


def downgrade() -> None:
    op.execute(sa.text(
        "ALTER TABLE inventory_assets ALTER COLUMN status TYPE VARCHAR(16)"
    ))
