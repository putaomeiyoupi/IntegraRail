"""0011 枚举 CHECK 收紧（第6项-②）

- supply_contracts.status / purchase_contracts.status：IN ('draft','active','completed','closed')
- supply_shipments.kind：IN ('order','arrive')
- 与 models.py 顶部 CONTRACT_STATUSES / SHIPMENT_KINDS 常量严格同步（DB 层兜底）；
  schemas 侧已加 Literal 校验，双层防护。
"""
from alembic import op

revision = "b2c4d6e8f0a1"
down_revision = "a1e3f5b7c9d2"

_CHECK_STATUS = "status IN ('draft', 'active', 'completed', 'closed')"
_CHECK_KIND = "kind IN ('order', 'arrive')"


def upgrade() -> None:
    op.create_check_constraint("ck_supply_contracts_status", "supply_contracts", _CHECK_STATUS)
    op.create_check_constraint("ck_purchase_contracts_status", "purchase_contracts", _CHECK_STATUS)
    op.create_check_constraint("ck_supply_shipments_kind", "supply_shipments", _CHECK_KIND)


def downgrade() -> None:
    op.drop_constraint("ck_supply_shipments_kind", "supply_shipments", type_="check")
    op.drop_constraint("ck_purchase_contracts_status", "purchase_contracts", type_="check")
    op.drop_constraint("ck_supply_contracts_status", "supply_contracts", type_="check")
