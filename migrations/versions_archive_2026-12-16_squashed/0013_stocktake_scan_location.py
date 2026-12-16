# -*- coding: utf-8 -*-
"""盘点扫描记录现场库位（R-0291 P3）。

判「位置不符（库位）」需要知道**盘点人扫码时站在哪个库位**，
只比对资产当前库位是无意义的（那永远相等）。

Revision ID: 0013_stocktake_scan_location
Revises: 0012_stocktake_assets
Create Date: 2026-12-03
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0013_stocktake_scan_location"
down_revision: Union[str, None] = "0012_stocktake_assets"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(sa.text(
        "ALTER TABLE wh_stocktake_assets ADD COLUMN IF NOT EXISTS scanned_location_id INTEGER"
    ))
    op.execute(sa.text(
        "ALTER TABLE wh_stocktake_assets DROP CONSTRAINT IF EXISTS fk_wsa_location"
    ))
    op.execute(sa.text("""
        ALTER TABLE wh_stocktake_assets
        ADD CONSTRAINT fk_wsa_location FOREIGN KEY (scanned_location_id)
        REFERENCES warehouse_locations (id) ON DELETE SET NULL
    """))


def downgrade() -> None:
    op.execute(sa.text("ALTER TABLE wh_stocktake_assets DROP CONSTRAINT IF EXISTS fk_wsa_location"))
    op.execute(sa.text(
        "ALTER TABLE wh_stocktake_assets DROP COLUMN IF EXISTS scanned_location_id"
    ))
