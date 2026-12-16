# -*- coding: utf-8 -*-
"""组装 / 拆分单据（R-0291 P4）。

业务原则（用户 2026-12-03 定调）：
- **按什么采购就按什么入库**，出入库过程不组装/拆分 ⇒ 一物一码始终成立；
- 库中单独提供「组装 / 拆分」：组装 +a 减 b、c，**新 a 赋新码**；
  拆分 -a 加 b、c，**a 的旧码留痕（disassembled）**；
- 组装/拆分可查历史：零件从哪来、到哪去。

拆分成本口径（用户选定）：b、c 按**各自当前均价**入账，与 a 的账面成本之间的差额
记 `cost_diff_amount`（正负都可能——零件可能比整件贵），作为损益记录，不进库存科目。

Revision ID: 0014_assembly_orders
Revises: 0013_stocktake_scan_location
Create Date: 2026-12-03
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0014_assembly_orders"
down_revision: Union[str, None] = "0013_stocktake_scan_location"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(sa.text("""
        CREATE TABLE IF NOT EXISTS assembly_orders (
            id                  SERIAL        NOT NULL,
            order_no            VARCHAR(60)   NOT NULL,
            type                VARCHAR(16)   NOT NULL,
            warehouse_id        INTEGER       NOT NULL,
            product_material_id INTEGER       NOT NULL,
            qty                 NUMERIC(14,4) NOT NULL,
            status              VARCHAR(16)   NOT NULL DEFAULT 'draft',
            total_cost          NUMERIC(14,4) NOT NULL DEFAULT 0,
            output_cost         NUMERIC(14,4) NOT NULL DEFAULT 0,
            cost_diff_amount    NUMERIC(14,4) NOT NULL DEFAULT 0,
            posted_by           INTEGER,
            posted_at           TIMESTAMPTZ,
            remark              TEXT,
            created_at          TIMESTAMPTZ   NOT NULL DEFAULT now(),
            CONSTRAINT assembly_orders_pkey PRIMARY KEY (id),
            CONSTRAINT uq_ao_no UNIQUE (order_no),
            CONSTRAINT fk_ao_wh FOREIGN KEY (warehouse_id) REFERENCES warehouses (id) ON DELETE RESTRICT,
            CONSTRAINT fk_ao_product FOREIGN KEY (product_material_id) REFERENCES materials (id) ON DELETE RESTRICT,
            CONSTRAINT fk_ao_user FOREIGN KEY (posted_by) REFERENCES users (id) ON DELETE SET NULL,
            CONSTRAINT ck_ao_type CHECK (type IN ('assemble','disassemble')),
            CONSTRAINT ck_ao_status CHECK (status IN ('draft','posted','void')),
            CONSTRAINT ck_ao_qty CHECK (qty > 0)
        )
    """))
    op.execute(sa.text("CREATE INDEX IF NOT EXISTS ix_ao_wh ON assembly_orders (warehouse_id)"))
    op.execute(sa.text("CREATE INDEX IF NOT EXISTS ix_ao_product ON assembly_orders (product_material_id)"))

    op.execute(sa.text("""
        CREATE TABLE IF NOT EXISTS assembly_lines (
            id          SERIAL        NOT NULL,
            order_id    INTEGER       NOT NULL,
            direction   VARCHAR(8)    NOT NULL,
            material_id INTEGER       NOT NULL,
            asset_id    INTEGER,
            qty         NUMERIC(14,4) NOT NULL,
            unit_cost   NUMERIC(14,6) NOT NULL DEFAULT 0,
            amount      NUMERIC(14,4) NOT NULL DEFAULT 0,
            CONSTRAINT assembly_lines_pkey PRIMARY KEY (id),
            CONSTRAINT fk_al_order FOREIGN KEY (order_id) REFERENCES assembly_orders (id) ON DELETE CASCADE,
            CONSTRAINT fk_al_material FOREIGN KEY (material_id) REFERENCES materials (id) ON DELETE RESTRICT,
            CONSTRAINT fk_al_asset FOREIGN KEY (asset_id) REFERENCES inventory_assets (id) ON DELETE SET NULL,
            CONSTRAINT ck_al_dir CHECK (direction IN ('in','out'))
        )
    """))
    op.execute(sa.text("CREATE INDEX IF NOT EXISTS ix_al_order ON assembly_lines (order_id)"))

    # 拆分后的旧码状态：与 consumed（被装进成品）区分，方向相反
    op.execute(sa.text("ALTER TABLE inventory_assets DROP CONSTRAINT IF EXISTS ck_ia_status"))
    op.execute(sa.text(
        "ALTER TABLE inventory_assets ADD CONSTRAINT ck_ia_status CHECK (status IN "
        "('in_stock','in_transit','delivered','consumed','missing','scrapped',"
        "'pending_inspection','disassembled'))"
    ))


def downgrade() -> None:
    op.execute(sa.text("DROP TABLE IF EXISTS assembly_lines"))
    op.execute(sa.text("DROP TABLE IF EXISTS assembly_orders"))
    op.execute(sa.text("ALTER TABLE inventory_assets DROP CONSTRAINT IF EXISTS ck_ia_status"))
    op.execute(sa.text(
        "ALTER TABLE inventory_assets ADD CONSTRAINT ck_ia_status CHECK (status IN "
        "('in_stock','in_transit','delivered','consumed','missing','scrapped','pending_inspection'))"
    ))
