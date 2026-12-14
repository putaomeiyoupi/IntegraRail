"""补 stock_reservations 审计触发器（0030 首次建表时遗漏，已同步修正 0030；本迁移保证已升级库补上）。"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0031_audit_stock_reservations"
down_revision: Union[str, None] = "0030_stock_reservations"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = "stock_reservations"


def upgrade() -> None:
    op.execute(sa.text(f"DROP TRIGGER IF EXISTS trg_audit_change ON {_TABLE}"))
    op.execute(sa.text(
        f"CREATE TRIGGER trg_audit_change AFTER INSERT OR UPDATE OR DELETE ON {_TABLE} "
        "FOR EACH ROW EXECUTE FUNCTION ssr_audit_change()"
    ))


def downgrade() -> None:
    op.execute(sa.text(f"DROP TRIGGER IF EXISTS trg_audit_change ON {_TABLE}"))
