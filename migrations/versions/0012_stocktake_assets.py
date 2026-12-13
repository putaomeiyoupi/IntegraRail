# -*- coding: utf-8 -*-
"""扫码/人工盘点记录（R-0291 P3）。

`wh_stocktake_items` 是按「物料 + 库位」的**账面行**（录 count_qty）；
本表记录**现场实际看到的**每一件 —— 扫到的码、或人工抄下来的编码。

两者分开的原因：一物一码物料的盘点单位是「件」，而账面行是「数量」。
混在一张表里会让「账上有 3 件、现场扫到 2 个码」无法表达。

⚠️ `UNIQUE(order_id, scanned_code)`：同一个码重复扫不记两条（现场会扫很多遍）。
⚠️ `asset_id` 可空：现场有、系统无（unknown）的码必须能落下来，否则盘盈无处安放。

Revision ID: 0012_stocktake_assets
Revises: 0011_asset_status_width
Create Date: 2026-12-03
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0012_stocktake_assets"
down_revision: Union[str, None] = "0011_asset_status_width"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(sa.text("""
        CREATE TABLE IF NOT EXISTS wh_stocktake_assets (
            id          SERIAL       NOT NULL,
            order_id    INTEGER      NOT NULL,
            asset_id    INTEGER,
            scanned_code VARCHAR(40) NOT NULL,
            scan_method VARCHAR(10)  NOT NULL DEFAULT 'scan',
            scanned_by  INTEGER,
            scanned_at  TIMESTAMPTZ  NOT NULL DEFAULT now(),
            resolved_action VARCHAR(30),
            resolved_at TIMESTAMPTZ,
            note        VARCHAR(200),
            CONSTRAINT wh_stocktake_assets_pkey PRIMARY KEY (id),
            CONSTRAINT uq_wsa_order_code UNIQUE (order_id, scanned_code),
            CONSTRAINT fk_wsa_order FOREIGN KEY (order_id)
                REFERENCES wh_stocktake_orders (id) ON DELETE CASCADE,
            CONSTRAINT fk_wsa_asset FOREIGN KEY (asset_id)
                REFERENCES inventory_assets (id) ON DELETE SET NULL,
            CONSTRAINT fk_wsa_user FOREIGN KEY (scanned_by)
                REFERENCES users (id) ON DELETE SET NULL,
            CONSTRAINT ck_wsa_method CHECK (scan_method IN ('scan','manual'))
        )
    """))
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_wsa_order ON wh_stocktake_assets (order_id)"
    ))
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_wsa_asset ON wh_stocktake_assets (asset_id)"
    ))


def downgrade() -> None:
    op.execute(sa.text("DROP TABLE IF EXISTS wh_stocktake_assets"))
