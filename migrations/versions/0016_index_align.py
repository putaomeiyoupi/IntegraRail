# -*- coding: utf-8 -*-
"""索引形态对齐（R-0291 P3/P4 收尾）。

`asset_cost_changes.ix_acc_asset` 在 0015 里建成了 `(asset_id, changed_at DESC)`，
但模型无法用普通 `Index` 表达 DESC ⇒ `alembic check` 永远报 remove+add。
重建为普通升序索引：查询是「按资产查最近变更」，`ORDER BY id DESC` 已能命中，
DESC 索引带来的收益不足以换取「迁移与模型不一致」。

Revision ID: 0016_index_align
Revises: 0015_asset_cost_changes
Create Date: 2026-12-03
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0016_index_align"
down_revision: Union[str, None] = "0015_asset_cost_changes"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(sa.text("DROP INDEX IF EXISTS ix_acc_asset"))
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_acc_asset ON asset_cost_changes (asset_id, changed_at)"
    ))


def downgrade() -> None:
    op.execute(sa.text("DROP INDEX IF EXISTS ix_acc_asset"))
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_acc_asset ON asset_cost_changes (asset_id, changed_at DESC)"
    ))
