"""0020 列表主查询复合索引（(contract_id, id)）

P2 性能项：8 张表的核心列表接口全部是 ``WHERE contract_id=? ORDER BY id DESC``，
此前仅有单列 ``contract_id`` 索引（过滤快、排序仍要额外 sort）。补复合索引后
PG 可在一个索引内同时完成过滤 + 排序（``ORDER BY id DESC`` 走索引反向扫描，
与 ``(contract_id, id DESC)`` 语义等价）。

- 仅新增索引，纯增益、无数据变更；
- ``IF NOT EXISTS`` 幂等，与 init_db 顺序无关（本库任何方式重建都安全）；
- 索引同时声明在 app/models.py 对应表的 ``__table_args__``（单一真源），
  保证 ``alembic check`` 不把「DB 有而元数据无」的索引判为 drift。
"""
from alembic import op

revision = "f0e1d2c3b4a5"
down_revision = "e2f3a4b5c6d7"
branch_labels = None
depends_on = None

# (索引名, 表名) —— 列固定为 (contract_id, id)，与 models.py __table_args__ 一致
_COMPOSITE_INDEXES = [
    ("ix_supply_shipments_contract_id_id", "supply_shipments"),
    ("ix_transfer_records_contract_id_id", "transfer_records"),
    ("ix_supply_collections_contract_id_id", "supply_collections"),
    ("ix_pricing_applies_contract_id_id", "pricing_applies"),
    ("ix_purchase_orders_contract_id_id", "purchase_orders"),
    ("ix_purchase_arrivals_contract_id_id", "purchase_arrivals"),
    ("ix_purchase_payments_contract_id_id", "purchase_payments"),
    ("ix_purchase_pricing_applies_contract_id_id", "purchase_pricing_applies"),
]


def upgrade() -> None:
    for name, table in _COMPOSITE_INDEXES:
        op.execute(
            f"CREATE INDEX IF NOT EXISTS {name} ON {table} (contract_id, id)"
        )


def downgrade() -> None:
    for name, _table in _COMPOSITE_INDEXES:
        op.execute(f"DROP INDEX IF EXISTS {name}")
