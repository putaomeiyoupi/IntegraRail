"""打印模板软停用 is_active（走查 M-18，2026-12-28）。

模板原本只能硬删：历史 print_logs.template_id 会悬空；且打印页没有任何「暂不使用」表达。
本迁移加 `print_templates.is_active`（默认 true）：DELETE 改为软停用、停用同时清默认；
list 默认只回在用（打印页候选），`include_inactive=1` 给模板编辑器看停用项以便重新启用。

Revision ID: 0046_print_tpl_is_active
Revises: 0045_sku_conv_arrival_split
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0046_print_tpl_is_active"
down_revision: Union[str, None] = "0045_sku_conv_arrival_split"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "print_templates",
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
    )


def downgrade() -> None:
    op.drop_column("print_templates", "is_active")
