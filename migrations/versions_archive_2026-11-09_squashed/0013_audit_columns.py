"""0013 审计字段统一（第2轮-2）

- updated_at：加到 21 个可变业务表（TIMESTAMPTZ NOT NULL DEFAULT now()），由
  `BEFORE UPDATE` 触发器自动维护（set_updated_at() 函数 + 每表一个触发器）——
  DB 级单一真源，ORM 直改/SQL 直改都会自动刷新。
- created_at：补齐 5 张原本缺失的表（supply_items / purchase_items /
  supply_qty_adjustments / purchase_qty_adjustments / categories）。
- 排除纯追加/系统表（qty_adjustments 只补 created_at 不加 updated_at；
  contract_permission_audit / ip_login_failures / shipment_no_seq 均不加）。
- 注意：新库由 init_db 的 create_all + 启动期裸 DDL 幂等创建同样函数/触发器
  （见 app/database.py），与迁移库功能一致。
"""
from alembic import op
import sqlalchemy as sa

revision = "d4e6f8a0b2c3"
down_revision = "c3d5e7f9a1b2"

_UPDATED_AT_TABLES = [
    "users", "customers", "suppliers", "materials", "attachments", "categories",
    "supply_contracts", "supply_items", "purchase_contracts", "purchase_items",
    "pricing_applies", "purchase_pricing_applies",
    "supply_shipments", "transfer_records", "purchase_arrivals", "purchase_orders",
    "supply_collections", "purchase_payments",
    "supply_demand_matches", "payment_matches", "user_contract_permission",
]
_CREATED_AT_TABLES = [
    "supply_items", "purchase_items",
    "supply_qty_adjustments", "purchase_qty_adjustments", "categories",
]

_FUNC_SQL = """
CREATE OR REPLACE FUNCTION set_updated_at() RETURNS trigger AS $$
BEGIN
    NEW.updated_at = now();
    RETURN NEW;
END;
$$ LANGUAGE plpgsql
"""


def upgrade() -> None:
    ts = sa.DateTime(timezone=True)
    for t in _CREATED_AT_TABLES:
        op.add_column(t, sa.Column("created_at", ts, nullable=False, server_default=sa.text("now()")))
    for t in _UPDATED_AT_TABLES:
        op.add_column(t, sa.Column("updated_at", ts, nullable=False, server_default=sa.text("now()")))
    op.execute(_FUNC_SQL)
    for t in _UPDATED_AT_TABLES:
        op.execute(
            f"CREATE TRIGGER trg_{t}_updated_at BEFORE UPDATE ON {t} "
            f"FOR EACH ROW EXECUTE FUNCTION set_updated_at()"
        )


def downgrade() -> None:
    for t in reversed(_UPDATED_AT_TABLES):
        op.execute(f"DROP TRIGGER IF EXISTS trg_{t}_updated_at ON {t}")
        op.drop_column(t, "updated_at")
    op.execute("DROP FUNCTION IF EXISTS set_updated_at()")
    for t in reversed(_CREATED_AT_TABLES):
        op.drop_column(t, "created_at")
