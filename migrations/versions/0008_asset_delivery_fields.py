# -*- coding: utf-8 -*-
"""资产去向与交付确认字段（R-0291 P3-B）。

- `project_node_id`：项目领用/现场装机的去向（`delivered` 时与 `warehouse_id` 二选一）
- `delivery_confirmed_at/by` + `delivery_note`：现场装机 → 客户仓 的手工确认（可挂附件佐证）

为什么位置用两个字段而不是新状态：状态表达「货在哪」（离开我方 = delivered），
字段表达「给谁/在哪」（客户仓 or 项目节点）。安装单位不是系统主体，不为它建状态。

Revision ID: 0008_asset_delivery_fields
Revises: 0007_project_node_contract
Create Date: 2026-12-03
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0008_asset_delivery_fields"
down_revision: Union[str, None] = "0007_project_node_contract"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(sa.text("ALTER TABLE inventory_assets ADD COLUMN IF NOT EXISTS project_node_id INTEGER"))
    op.execute(sa.text(
        "ALTER TABLE inventory_assets ADD COLUMN IF NOT EXISTS delivery_confirmed_at TIMESTAMPTZ"
    ))
    op.execute(sa.text(
        "ALTER TABLE inventory_assets ADD COLUMN IF NOT EXISTS delivery_confirmed_by INTEGER"
    ))
    op.execute(sa.text(
        "ALTER TABLE inventory_assets ADD COLUMN IF NOT EXISTS delivery_note VARCHAR(500)"
    ))
    op.execute(sa.text("ALTER TABLE inventory_assets DROP CONSTRAINT IF EXISTS fk_ia_project_node"))
    op.execute(sa.text("""
        ALTER TABLE inventory_assets
        ADD CONSTRAINT fk_ia_project_node FOREIGN KEY (project_node_id)
        REFERENCES project_nodes (id) ON DELETE SET NULL
    """))
    op.execute(sa.text("ALTER TABLE inventory_assets DROP CONSTRAINT IF EXISTS fk_ia_confirmed_by"))
    op.execute(sa.text("""
        ALTER TABLE inventory_assets
        ADD CONSTRAINT fk_ia_confirmed_by FOREIGN KEY (delivery_confirmed_by)
        REFERENCES users (id) ON DELETE SET NULL
    """))
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_ia_project_node ON inventory_assets (project_node_id)"
    ))


def downgrade() -> None:
    op.execute(sa.text("ALTER TABLE inventory_assets DROP CONSTRAINT IF EXISTS fk_ia_confirmed_by"))
    op.execute(sa.text("ALTER TABLE inventory_assets DROP CONSTRAINT IF EXISTS fk_ia_project_node"))
    op.execute(sa.text("DROP INDEX IF EXISTS ix_ia_project_node"))
    for col in ("project_node_id", "delivery_confirmed_at", "delivery_confirmed_by", "delivery_note"):
        op.execute(sa.text(f"ALTER TABLE inventory_assets DROP COLUMN IF EXISTS {col}"))
