# -*- coding: utf-8 -*-
"""资产成本变更历史（R-0291 P4）。

用户 2026-12-03 定调：拆解时零件**随行就市**（按当前均价重估），
但**必须在码上记录这次变化** —— 否则同一个码拆前 100、拆后 120，
两年后无法解释「为什么成本变了、谁改的、依据哪张单」。

Revision ID: 0015_asset_cost_changes
Revises: 0014_assembly_orders
Create Date: 2026-12-03
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0015_asset_cost_changes"
down_revision: Union[str, None] = "0014_assembly_orders"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(sa.text("""
        CREATE TABLE IF NOT EXISTS asset_cost_changes (
            id          SERIAL        NOT NULL,
            asset_id    INTEGER       NOT NULL,
            old_cost    NUMERIC(14,6) NOT NULL,
            new_cost    NUMERIC(14,6) NOT NULL,
            diff        NUMERIC(14,6) NOT NULL,
            source_type VARCHAR(30)   NOT NULL,
            source_id   INTEGER,
            source_no   VARCHAR(60),
            changed_by  INTEGER,
            changed_at  TIMESTAMPTZ   NOT NULL DEFAULT now(),
            note        VARCHAR(200),
            CONSTRAINT asset_cost_changes_pkey PRIMARY KEY (id),
            CONSTRAINT fk_acc_asset FOREIGN KEY (asset_id)
                REFERENCES inventory_assets (id) ON DELETE CASCADE,
            CONSTRAINT fk_acc_user FOREIGN KEY (changed_by)
                REFERENCES users (id) ON DELETE SET NULL
        )
    """))
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_acc_asset ON asset_cost_changes (asset_id, changed_at DESC)"
    ))


def downgrade() -> None:
    op.execute(sa.text("DROP TABLE IF EXISTS asset_cost_changes"))
