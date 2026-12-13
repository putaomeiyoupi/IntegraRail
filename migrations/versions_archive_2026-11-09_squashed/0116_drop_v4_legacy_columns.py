"""v4 §7.1：删除已退场的旧字段（批 1a 承诺的「批 3 随代码删除」收尾）

删除：
- ``warehouses.supply_contract_id`` / ``purchase_contract_id``
  （连同「二选一」CHECK：历史约束名 ``ck_warehouses_one_contract``；
  兼容早期命名 ``ck_wh_contract_exclusive``）
- ``supply_shipments.delivery_address`` / ``to_customer_address_id``
- ``transfer_records.to_customer_address_id`` / ``to_display``

``party_addresses`` 表本身**保留**（§7.1 只要求业务链移除；地址簿仍作主数据，
后续可单独下线）。列上的 FK 随列一起被 PG 自动删除，无需逐条 DROP。

全部语句幂等（DROP … IF EXISTS）。downgrade 按 0108 的原始形态恢复列与约束；
0114 已删的旧 CHECK（``ck_ss_place_by_kind`` / ``ck_tr_*``）**不**在此恢复。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a4c7f0b3d982"
down_revision: Union[str, None] = "f3b6c9d2a754"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ---- warehouses：合同挂载退场（合同与仓不再一一绑定） ----
    op.execute(sa.text("ALTER TABLE warehouses DROP CONSTRAINT IF EXISTS ck_warehouses_one_contract"))
    op.execute(sa.text("ALTER TABLE warehouses DROP CONSTRAINT IF EXISTS ck_wh_contract_exclusive"))
    op.execute(sa.text("ALTER TABLE warehouses DROP COLUMN IF EXISTS supply_contract_id"))
    op.execute(sa.text("ALTER TABLE warehouses DROP COLUMN IF EXISTS purchase_contract_id"))

    # ---- supply_shipments：收货地址簿退场（目的仓就是收货地） ----
    op.execute(sa.text("ALTER TABLE supply_shipments DROP COLUMN IF EXISTS delivery_address"))
    op.execute(sa.text("ALTER TABLE supply_shipments DROP COLUMN IF EXISTS to_customer_address_id"))

    # ---- transfer_records：目标只剩客户仓 ----
    op.execute(sa.text("ALTER TABLE transfer_records DROP COLUMN IF EXISTS to_customer_address_id"))
    op.execute(sa.text("ALTER TABLE transfer_records DROP COLUMN IF EXISTS to_display"))


def _add_fk(table: str, name: str, column: str, ref: str, ondelete: str) -> None:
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


def downgrade() -> None:
    op.execute(sa.text("ALTER TABLE warehouses ADD COLUMN IF NOT EXISTS supply_contract_id INTEGER"))
    op.execute(sa.text("ALTER TABLE warehouses ADD COLUMN IF NOT EXISTS purchase_contract_id INTEGER"))
    _add_fk("warehouses", "fk_wh_supply_contract", "supply_contract_id", "supply_contracts", "SET NULL")
    _add_fk("warehouses", "fk_wh_purchase_contract", "purchase_contract_id", "purchase_contracts", "SET NULL")
    op.execute(sa.text("""
        DO $$ BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'ck_warehouses_one_contract') THEN
                ALTER TABLE warehouses ADD CONSTRAINT ck_warehouses_one_contract
                    CHECK (supply_contract_id IS NULL OR purchase_contract_id IS NULL);
            END IF;
        END $$;
    """))

    op.execute(sa.text("ALTER TABLE supply_shipments ADD COLUMN IF NOT EXISTS delivery_address VARCHAR(255)"))
    op.execute(sa.text("ALTER TABLE supply_shipments ADD COLUMN IF NOT EXISTS to_customer_address_id INTEGER"))
    _add_fk("supply_shipments", "fk_ss_to_customer_address", "to_customer_address_id", "party_addresses", "RESTRICT")

    op.execute(sa.text("ALTER TABLE transfer_records ADD COLUMN IF NOT EXISTS to_customer_address_id INTEGER"))
    op.execute(sa.text("ALTER TABLE transfer_records ADD COLUMN IF NOT EXISTS to_display VARCHAR(200)"))
    _add_fk("transfer_records", "fk_tr_to_customer_address", "to_customer_address_id", "party_addresses", "RESTRICT")
