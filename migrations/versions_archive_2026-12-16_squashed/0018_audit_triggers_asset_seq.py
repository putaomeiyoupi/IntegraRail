# -*- coding: utf-8 -*-
"""补 `asset_code_seq` / `asset_label_reprints` 的审计触发器（R-0291 收尾）。

0017 只补了 6 张，`test_all_business_tables_have_audit_trigger` 又抓到这 2 张
（P1 加表时一起漏的）。两张都是资产域的写操作记录，审计价值明确：
- `asset_code_seq`：件号序列被推进/重置（回收事故的取证点）；
- `asset_label_reprints`：补打标签（次数异常是审计线索）。

Revision ID: 0018_audit_triggers_asset_seq
Revises: 0017_audit_triggers_asset_tables
Create Date: 2026-12-03
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0018_audit_triggers_asset_seq"
down_revision: Union[str, None] = "0017_audit_triggers_asset_tables"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLES = ("asset_code_seq", "asset_label_reprints")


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
