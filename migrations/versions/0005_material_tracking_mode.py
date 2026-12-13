# -*- coding: utf-8 -*-
"""物资记账模式（R-0291 P1）：materials.tracking_mode。

取值：`serial`（一物一码，设备/整机）/ `quantity`（数量记账，耗材）。
默认 `quantity` 是刻意的：新建物料不该默认要求录码，否则耗材会被迫走个体台账。

⚠️ 不加 DB CHECK：枚举日后可能扩（如 batch），校验放 Pydantic，
   避免每扩一次都要再写一个迁移。

Revision ID: 0005_material_tracking_mode
Revises: 0004_module_material
Create Date: 2026-12-02
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0005_material_tracking_mode"
down_revision: Union[str, None] = "0004_module_material"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(sa.text(
        "ALTER TABLE materials ADD COLUMN IF NOT EXISTS tracking_mode VARCHAR(16) "
        "NOT NULL DEFAULT 'quantity'"
    ))


def downgrade() -> None:
    op.execute(sa.text("ALTER TABLE materials DROP COLUMN IF EXISTS tracking_mode"))
