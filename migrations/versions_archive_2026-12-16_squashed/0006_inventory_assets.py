# -*- coding: utf-8 -*-
"""一物一码资产台账（R-0291 P2）。

新增：
- `inventory_assets`    个体台账（serial 物料每件一行）
- `asset_code_seq`      件号全局序列（单行，只增不回收）
- `asset_label_reprints` 标签补打记录
- `wh_doc_assets`       单据 ↔ 资产关联（一行多件：单据仍是数量行）
- `stock_moves` 新增 `entry_origin` / `purchase_contract_id` / `supply_contract_id`

设计要点
--------
- 资产码**终身唯一、绝不回收**：件号取自 `asset_code_seq`，与单据号的「可回收」机制分开。
- 单据明细**不展开成 N 行**：保留 `qty`，用 `wh_doc_assets` 挂 N 个资产；否则金额/税额/打印全要重算。
- `entry_origin` NOT NULL 但有 server_default='manual'：仅用于**回填历史行**；
  新代码路径必须显式传值（结构守卫可查），否则「忘记传」会被伪装成人工录入。
- FK 全部显式命名且与 SQLAlchemy 侧一致（项目 DDL 纪律，否则对象差分守卫报 drift）。

Revision ID: 0006_inventory_assets
Revises: 0005_material_tracking_mode
Create Date: 2026-12-02
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0006_inventory_assets"
down_revision: Union[str, None] = "0005_material_tracking_mode"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ---------------- 件号全局序列（单行） ----------------
    op.execute(sa.text("""
        CREATE TABLE IF NOT EXISTS asset_code_seq (
            id          INTEGER      NOT NULL,
            next_seq    BIGINT       NOT NULL DEFAULT 1,
            updated_at  TIMESTAMPTZ  NOT NULL DEFAULT now(),
            CONSTRAINT asset_code_seq_pkey PRIMARY KEY (id),
            CONSTRAINT ck_asset_code_seq_single CHECK (id = 1),
            CONSTRAINT ck_asset_code_seq_positive CHECK (next_seq >= 1)
        )
    """))
    op.execute(sa.text(
        "INSERT INTO asset_code_seq (id, next_seq) VALUES (1, 1) ON CONFLICT (id) DO NOTHING"
    ))

    # ---------------- 个体台账 ----------------
    op.execute(sa.text("""
        CREATE TABLE IF NOT EXISTS inventory_assets (
            id                          SERIAL       NOT NULL,
            asset_code                  VARCHAR(32)  NOT NULL,
            material_id                 INTEGER      NOT NULL,
            material_code_snapshot      VARCHAR(40)  NOT NULL,
            warehouse_id                INTEGER,
            location_id                 INTEGER,
            status                      VARCHAR(16)  NOT NULL DEFAULT 'in_stock',
            unit_cost                   NUMERIC(18,4) NOT NULL DEFAULT 0,
            vendor_serial               VARCHAR(120),
            label_status                VARCHAR(16)  NOT NULL DEFAULT 'pending',
            confirmed_at                TIMESTAMPTZ,
            inbound_doc_type            VARCHAR(20),
            inbound_doc_id              INTEGER,
            inbound_at                  TIMESTAMPTZ,
            outbound_doc_type           VARCHAR(20),
            outbound_doc_id             INTEGER,
            outbound_at                 TIMESTAMPTZ,
            customer_id                 INTEGER,
            contract_id                 INTEGER,
            inbound_purchase_contract_id INTEGER,
            allocated_supply_contract_id INTEGER,
            parent_asset_id             INTEGER,
            remark                      TEXT,
            created_at                  TIMESTAMPTZ  NOT NULL DEFAULT now(),
            updated_at                  TIMESTAMPTZ  NOT NULL DEFAULT now(),
            CONSTRAINT inventory_assets_pkey PRIMARY KEY (id),
            CONSTRAINT uq_inventory_assets_code UNIQUE (asset_code),
            CONSTRAINT fk_ia_material FOREIGN KEY (material_id)
                REFERENCES materials (id) ON DELETE RESTRICT,
            CONSTRAINT fk_ia_warehouse FOREIGN KEY (warehouse_id)
                REFERENCES warehouses (id) ON DELETE RESTRICT,
            CONSTRAINT fk_ia_location FOREIGN KEY (location_id)
                REFERENCES warehouse_locations (id) ON DELETE SET NULL,
            CONSTRAINT fk_ia_customer FOREIGN KEY (customer_id)
                REFERENCES customers (id) ON DELETE SET NULL,
            CONSTRAINT fk_ia_contract FOREIGN KEY (contract_id)
                REFERENCES supply_contracts (id) ON DELETE SET NULL,
            CONSTRAINT fk_ia_in_purchase FOREIGN KEY (inbound_purchase_contract_id)
                REFERENCES purchase_contracts (id) ON DELETE SET NULL,
            CONSTRAINT fk_ia_alloc_supply FOREIGN KEY (allocated_supply_contract_id)
                REFERENCES supply_contracts (id) ON DELETE SET NULL,
            CONSTRAINT fk_ia_parent FOREIGN KEY (parent_asset_id)
                REFERENCES inventory_assets (id) ON DELETE SET NULL,
            CONSTRAINT ck_ia_status CHECK (status IN
                ('in_stock','in_transit','delivered','consumed','missing','scrapped')),
            CONSTRAINT ck_ia_label CHECK (label_status IN ('pending','printed','confirmed'))
        )
    """))
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_ia_material ON inventory_assets (material_id)"
    ))
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_ia_wh_status ON inventory_assets (warehouse_id, status)"
    ))
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_ia_parent ON inventory_assets (parent_asset_id)"
    ))
    # 厂商序列号：同一物料内非空唯一（挡住「同一台设备录两次」）
    op.execute(sa.text(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_ia_vendor_serial "
        "ON inventory_assets (material_id, vendor_serial) "
        "WHERE vendor_serial IS NOT NULL AND vendor_serial <> ''"
    ))

    # ---------------- 单据 ↔ 资产 ----------------
    op.execute(sa.text("""
        CREATE TABLE IF NOT EXISTS wh_doc_assets (
            id           SERIAL      NOT NULL,
            doc_type     VARCHAR(20) NOT NULL,
            doc_id       INTEGER     NOT NULL,
            doc_item_id  INTEGER,
            asset_id     INTEGER     NOT NULL,
            role         VARCHAR(16) NOT NULL DEFAULT 'deliver',
            created_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT wh_doc_assets_pkey PRIMARY KEY (id),
            CONSTRAINT fk_wda_asset FOREIGN KEY (asset_id)
                REFERENCES inventory_assets (id) ON DELETE RESTRICT,
            CONSTRAINT ck_wda_role CHECK (role IN ('produce','deliver','consume','return'))
        )
    """))
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_wda_doc ON wh_doc_assets (doc_type, doc_id)"
    ))
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_wda_asset ON wh_doc_assets (asset_id)"
    ))

    # ---------------- 标签补打记录 ----------------
    op.execute(sa.text("""
        CREATE TABLE IF NOT EXISTS asset_label_reprints (
            id            SERIAL      NOT NULL,
            asset_id      INTEGER     NOT NULL,
            reprinted_by  INTEGER,
            reprinted_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
            note          VARCHAR(200),
            CONSTRAINT asset_label_reprints_pkey PRIMARY KEY (id),
            CONSTRAINT fk_alr_asset FOREIGN KEY (asset_id)
                REFERENCES inventory_assets (id) ON DELETE CASCADE,
            CONSTRAINT fk_alr_user FOREIGN KEY (reprinted_by)
                REFERENCES users (id) ON DELETE SET NULL
        )
    """))
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_alr_asset ON asset_label_reprints (asset_id)"
    ))

    # ---------------- 流水加列 ----------------
    op.execute(sa.text(
        "ALTER TABLE stock_moves ADD COLUMN IF NOT EXISTS entry_origin VARCHAR(16) "
        "NOT NULL DEFAULT 'manual'"
    ))
    op.execute(sa.text(
        "ALTER TABLE stock_moves ADD COLUMN IF NOT EXISTS purchase_contract_id INTEGER"
    ))
    op.execute(sa.text(
        "ALTER TABLE stock_moves ADD COLUMN IF NOT EXISTS supply_contract_id INTEGER"
    ))
    op.execute(sa.text(
        "ALTER TABLE stock_moves DROP CONSTRAINT IF EXISTS ck_sm_entry_origin"
    ))
    op.execute(sa.text(
        "ALTER TABLE stock_moves ADD CONSTRAINT ck_sm_entry_origin "
        "CHECK (entry_origin IN ('auto','manual','system'))"
    ))
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_sm_purchase_contract ON stock_moves (purchase_contract_id)"
    ))
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_sm_supply_contract ON stock_moves (supply_contract_id)"
    ))


def downgrade() -> None:
    op.execute(sa.text("ALTER TABLE stock_moves DROP CONSTRAINT IF EXISTS ck_sm_entry_origin"))
    for col in ("entry_origin", "purchase_contract_id", "supply_contract_id"):
        op.execute(sa.text(f"ALTER TABLE stock_moves DROP COLUMN IF EXISTS {col}"))
    op.execute(sa.text("DROP TABLE IF EXISTS asset_label_reprints"))
    op.execute(sa.text("DROP TABLE IF EXISTS wh_doc_assets"))
    op.execute(sa.text("DROP TABLE IF EXISTS inventory_assets"))
    op.execute(sa.text("DROP TABLE IF EXISTS asset_code_seq"))
