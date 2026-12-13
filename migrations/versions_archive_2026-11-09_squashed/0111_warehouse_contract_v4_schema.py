"""仓库 × 合同 v4：Schema 增量（批 1a）

新增（不改动存量列 / 不删除旧列）：
- warehouses.is_virtual
- supply_shipments.to_warehouse_id / fulfillment / match_id
- purchase_orders.from_warehouse_id
- purchase_arrivals.from_warehouse_id / match_id
- supply_demand_matches.supplier_warehouse_id / movement_id / fulfilled_qty / status
- wh_transfer_orders.movement_type / mode（升级为统一移动单）
- wh_movement_links（移动单 ↔ 业务单据，source 唯一）

旧列（warehouses.supply_contract_id / purchase_contract_id、supply_shipments.delivery_address 等）
在批 3「地址退场 / 合同与仓解绑」时随代码一起删除，避免中间态代码引用已删列。

全部语句幂等：ADD COLUMN IF NOT EXISTS / CREATE INDEX IF NOT EXISTS /
CREATE TABLE IF NOT EXISTS + pg_constraint 存在性判断。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "b8d2e5f0c317"
down_revision: Union[str, None] = "a7c1d4e9b216"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _add_fk(table: str, name: str, column: str, ref: str, ondelete: str = "RESTRICT") -> None:
    op.execute(sa.text(f"""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = '{name}') THEN
                ALTER TABLE {table}
                ADD CONSTRAINT {name} FOREIGN KEY ({column})
                REFERENCES {ref}(id) ON DELETE {ondelete};
            END IF;
        END $$;
    """))


def _add_check(table: str, name: str, expr: str) -> None:
    op.execute(sa.text(f"""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = '{name}') THEN
                ALTER TABLE {table} ADD CONSTRAINT {name} CHECK ({expr});
            END IF;
        END $$;
    """))


def upgrade() -> None:
    # ---- warehouses ----
    op.execute(sa.text(
        "ALTER TABLE warehouses ADD COLUMN IF NOT EXISTS is_virtual BOOLEAN NOT NULL DEFAULT false"
    ))

    # ---- supply_shipments（目的仓 / 履约方式 / 匹配） ----
    op.execute(sa.text("ALTER TABLE supply_shipments ADD COLUMN IF NOT EXISTS to_warehouse_id INTEGER"))
    op.execute(sa.text(
        "ALTER TABLE supply_shipments ADD COLUMN IF NOT EXISTS fulfillment VARCHAR(20) NOT NULL DEFAULT 'purchase'"
    ))
    op.execute(sa.text("ALTER TABLE supply_shipments ADD COLUMN IF NOT EXISTS match_id INTEGER"))
    _add_fk("supply_shipments", "fk_ss_to_warehouse", "to_warehouse_id", "warehouses")
    op.execute(sa.text("CREATE INDEX IF NOT EXISTS ix_ss_to_warehouse ON supply_shipments (to_warehouse_id)"))
    op.execute(sa.text("CREATE INDEX IF NOT EXISTS ix_ss_match ON supply_shipments (match_id)"))

    # ---- purchase_orders（源仓 = 供应商仓） ----
    op.execute(sa.text("ALTER TABLE purchase_orders ADD COLUMN IF NOT EXISTS from_warehouse_id INTEGER"))
    _add_fk("purchase_orders", "fk_po_from_wh", "from_warehouse_id", "warehouses")
    op.execute(sa.text("CREATE INDEX IF NOT EXISTS ix_po_from_wh ON purchase_orders (from_warehouse_id)"))

    # ---- purchase_arrivals（源仓 / 匹配） ----
    op.execute(sa.text("ALTER TABLE purchase_arrivals ADD COLUMN IF NOT EXISTS from_warehouse_id INTEGER"))
    op.execute(sa.text("ALTER TABLE purchase_arrivals ADD COLUMN IF NOT EXISTS match_id INTEGER"))
    _add_fk("purchase_arrivals", "fk_parr_from_warehouse", "from_warehouse_id", "warehouses")
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_parr_from_warehouse ON purchase_arrivals (from_warehouse_id)"
    ))
    op.execute(sa.text("CREATE INDEX IF NOT EXISTS ix_parr_match ON purchase_arrivals (match_id)"))

    # ---- supply_demand_matches（供应商仓 / 移动单 / 已到货 / 状态） ----
    op.execute(sa.text(
        "ALTER TABLE supply_demand_matches ADD COLUMN IF NOT EXISTS supplier_warehouse_id INTEGER"
    ))
    op.execute(sa.text("ALTER TABLE supply_demand_matches ADD COLUMN IF NOT EXISTS movement_id INTEGER"))
    op.execute(sa.text(
        "ALTER TABLE supply_demand_matches ADD COLUMN IF NOT EXISTS fulfilled_qty "
        "NUMERIC(14,4) NOT NULL DEFAULT 0"
    ))
    op.execute(sa.text(
        "ALTER TABLE supply_demand_matches ADD COLUMN IF NOT EXISTS status "
        "VARCHAR(20) NOT NULL DEFAULT 'matched'"
    ))
    _add_fk("supply_demand_matches", "fk_sdm_supplier_warehouse", "supplier_warehouse_id", "warehouses")
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_sdm_supplier_warehouse ON supply_demand_matches (supplier_warehouse_id)"
    ))
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_sdm_movement ON supply_demand_matches (movement_id)"
    ))
    _add_check(
        "supply_demand_matches", "ck_sdm_status",
        "status IN ('matched','arrived','transferred','void')",
    )

    # ---- wh_transfer_orders（升级为统一移动单） ----
    op.execute(sa.text(
        "ALTER TABLE wh_transfer_orders ADD COLUMN IF NOT EXISTS movement_type "
        "VARCHAR(20) NOT NULL DEFAULT 'transfer'"
    ))
    op.execute(sa.text(
        "ALTER TABLE wh_transfer_orders ADD COLUMN IF NOT EXISTS mode "
        "VARCHAR(20) NOT NULL DEFAULT 'two_step'"
    ))
    _add_check(
        "wh_transfer_orders", "ck_wto_movement_type",
        "movement_type IN ('procurement','delivery','transfer')",
    )
    _add_check(
        "wh_transfer_orders", "ck_wto_movement_mode",
        "mode IN ('one_step','two_step')",
    )

    # ---- wh_movement_links ----
    op.execute(sa.text("""
        CREATE TABLE IF NOT EXISTS wh_movement_links (
            id SERIAL NOT NULL,
            movement_id INTEGER NOT NULL,
            source_type VARCHAR(30) NOT NULL,
            source_id INTEGER NOT NULL,
            source_no VARCHAR(60),
            created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT wh_movement_links_pkey PRIMARY KEY (id),
            CONSTRAINT uq_wml_source UNIQUE (source_type, source_id),
            CONSTRAINT fk_wml_movement FOREIGN KEY (movement_id)
                REFERENCES wh_transfer_orders (id) ON DELETE CASCADE
        )
    """))
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_wml_movement ON wh_movement_links (movement_id)"
    ))
    op.execute(sa.text("DROP TRIGGER IF EXISTS trg_audit_change ON wh_movement_links"))
    op.execute(sa.text(
        "CREATE TRIGGER trg_audit_change AFTER INSERT OR UPDATE OR DELETE ON wh_movement_links "
        "FOR EACH ROW EXECUTE FUNCTION ssr_audit_change()"
    ))


def downgrade() -> None:
    op.execute(sa.text("DROP TABLE IF EXISTS wh_movement_links"))
    op.execute(sa.text("ALTER TABLE wh_transfer_orders DROP CONSTRAINT IF EXISTS ck_wto_movement_mode"))
    op.execute(sa.text("ALTER TABLE wh_transfer_orders DROP CONSTRAINT IF EXISTS ck_wto_movement_type"))
    op.execute(sa.text("ALTER TABLE wh_transfer_orders DROP COLUMN IF EXISTS mode"))
    op.execute(sa.text("ALTER TABLE wh_transfer_orders DROP COLUMN IF EXISTS movement_type"))

    op.execute(sa.text("ALTER TABLE supply_demand_matches DROP CONSTRAINT IF EXISTS ck_sdm_status"))
    op.execute(sa.text("DROP INDEX IF EXISTS ix_sdm_movement"))
    op.execute(sa.text("DROP INDEX IF EXISTS ix_sdm_supplier_warehouse"))
    op.execute(sa.text(
        "ALTER TABLE supply_demand_matches DROP CONSTRAINT IF EXISTS fk_sdm_supplier_warehouse"
    ))
    op.execute(sa.text("ALTER TABLE supply_demand_matches DROP COLUMN IF EXISTS status"))
    op.execute(sa.text("ALTER TABLE supply_demand_matches DROP COLUMN IF EXISTS fulfilled_qty"))
    op.execute(sa.text("ALTER TABLE supply_demand_matches DROP COLUMN IF EXISTS movement_id"))
    op.execute(sa.text("ALTER TABLE supply_demand_matches DROP COLUMN IF EXISTS supplier_warehouse_id"))

    op.execute(sa.text("DROP INDEX IF EXISTS ix_parr_match"))
    op.execute(sa.text("DROP INDEX IF EXISTS ix_parr_from_warehouse"))
    op.execute(sa.text("ALTER TABLE purchase_arrivals DROP CONSTRAINT IF EXISTS fk_parr_from_warehouse"))
    op.execute(sa.text("ALTER TABLE purchase_arrivals DROP COLUMN IF EXISTS match_id"))
    op.execute(sa.text("ALTER TABLE purchase_arrivals DROP COLUMN IF EXISTS from_warehouse_id"))

    op.execute(sa.text("DROP INDEX IF EXISTS ix_po_from_wh"))
    op.execute(sa.text("ALTER TABLE purchase_orders DROP CONSTRAINT IF EXISTS fk_po_from_wh"))
    op.execute(sa.text("ALTER TABLE purchase_orders DROP COLUMN IF EXISTS from_warehouse_id"))

    op.execute(sa.text("DROP INDEX IF EXISTS ix_ss_match"))
    op.execute(sa.text("DROP INDEX IF EXISTS ix_ss_to_warehouse"))
    op.execute(sa.text("ALTER TABLE supply_shipments DROP CONSTRAINT IF EXISTS fk_ss_to_warehouse"))
    op.execute(sa.text("ALTER TABLE supply_shipments DROP COLUMN IF EXISTS match_id"))
    op.execute(sa.text("ALTER TABLE supply_shipments DROP COLUMN IF EXISTS fulfillment"))
    op.execute(sa.text("ALTER TABLE supply_shipments DROP COLUMN IF EXISTS to_warehouse_id"))

    op.execute(sa.text("ALTER TABLE warehouses DROP COLUMN IF EXISTS is_virtual"))
