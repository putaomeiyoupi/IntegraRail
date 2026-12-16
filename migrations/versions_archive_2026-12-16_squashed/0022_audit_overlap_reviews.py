"""补 `stock_overlap_reviews` 的审计触发器（R-0328 收尾）。

⚠️ revision 名必须 ≤32 字符（`alembic_version.version_num` 是 VARCHAR(32)），
    原名 `0022_audit_trigger_overlap_reviews`(36) 会直接 StringDataRightTruncation。

0021 建表时漏了 —— `test_all_business_tables_have_audit_trigger` 抓到（这正是它存在的意义）。
这张表记的是「人工核实结论」，审计价值明确：谁在什么时候把一对疑似重复判成「两批」，
是事后追责与口径校准的依据。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0022_audit_overlap_reviews"
down_revision: Union[str, None] = "0021_stock_overlap_reviews"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLES = ("stock_overlap_reviews",)


def upgrade() -> None:
    for t in _TABLES:
        op.execute(sa.text(f"DROP TRIGGER IF EXISTS trg_audit_change ON {t}"))
        op.execute(sa.text(
            f"CREATE TRIGGER trg_audit_change AFTER INSERT OR UPDATE OR DELETE ON {t} "
            "FOR EACH ROW EXECUTE FUNCTION ssr_audit_change()"
        ))


def downgrade() -> None:
    for t in _TABLES:
        op.execute(sa.text(f"DROP TRIGGER IF EXISTS trg_audit_change ON {t}"))
