# -*- coding: utf-8 -*-
"""给资产/组装/盘点相关 6 张表补审计触发器（R-0291 收尾）。

`test_all_business_tables_have_audit_trigger` 抓到：从零建库后这 6 张表**没有任何审计**
（2026-11-09 删掉 `init_db.ensure_audit_triggers()` 启动期兜底后，新增表必须在迁移里
自己挂触发器 —— 我加表时漏了）。

其中 `inventory_assets` / `wh_doc_assets` 是 P1 就漏的，不是本次引入；
`wh_stocktake_assets`(0012) / `assembly_*`(0014) / `asset_cost_changes`(0015) 是本次引入。

Revision ID: 0017_audit_triggers_asset_tables
Revises: 0016_index_align
Create Date: 2026-12-03
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0017_audit_triggers_asset_tables"
down_revision: Union[str, None] = "0016_index_align"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLES = (
    "inventory_assets", "wh_doc_assets", "wh_stocktake_assets",
    "assembly_orders", "assembly_lines", "asset_cost_changes",
)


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
