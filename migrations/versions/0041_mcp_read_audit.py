"""MCP 业务只读工具审计表（2026-12-22，设计 system_design_mcp_data.md §6 · PLAN WP2）

新增 `mcp_read_audit`（append-only）：
- `actor_id` FK → users.id（默认 RESTRICT，同 mcp_search_audit）；
- `tool varchar(64)` + CheckConstraint 白名单（当前 `contract_list` / `contract_get`；
  WP5–WP7 追加工具时需**新迁移重建约束**，与模型 `MCP_READ_AUDIT_TOOLS` 同步）；
- `outcome varchar(16)` + CheckConstraint（ok / denied / error）；
- 索引 `(tool, id)` 与 `(actor_id, id)`（审计中心过滤主模式）；
- 挂通用审计触发器 `trg_audit_change`（与既有审计表同策略，见 app/audit.py 纪律）。

无数据回填；`downgrade` 删表（索引与触发器随表删除）。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0041_mcp_read_audit"
down_revision: Union[str, None] = "0040_location_code_unique"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "mcp_read_audit",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("actor_id", sa.Integer(), nullable=False),
        sa.Column("tool", sa.String(length=64), nullable=False),
        sa.Column("params", sa.String(length=500), nullable=True),
        sa.Column("target_id", sa.BigInteger(), nullable=True),
        sa.Column("hit_count", sa.Integer(), nullable=True),
        sa.Column("outcome", sa.String(length=16), nullable=False),
        sa.Column("duration_ms", sa.Integer(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "tool in ('contract_list', 'contract_get')",
            name="ck_mcp_read_audit_tool",
        ),
        sa.CheckConstraint(
            "outcome in ('ok', 'denied', 'error')",
            name="ck_mcp_read_audit_outcome",
        ),
        sa.ForeignKeyConstraint(
            ["actor_id"], ["users.id"], name="fk_mcp_read_audit_actor_users"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_mra_actor_id", "mcp_read_audit", ["actor_id", "id"], unique=False)
    op.create_index("ix_mra_tool_id", "mcp_read_audit", ["tool", "id"], unique=False)
    op.execute(
        sa.text(
            "CREATE TRIGGER trg_audit_change AFTER INSERT OR DELETE OR UPDATE "
            "ON mcp_read_audit FOR EACH ROW EXECUTE FUNCTION ssr_audit_change()"
        )
    )


def downgrade() -> None:
    op.drop_table("mcp_read_audit")
