"""0061 MCP 检索审计表（mcp_search_audit，`R-0041`，2026-09-23）

背景
----
`R-0041`（发布前待办册 ⑤）：MCP 检索**无审计留痕** —— `app/mcp/` 只有 auth/server/visible 三个文件，
全 `app/` grep audit_log / AuditLog / record_audit / search_log **零命中**。也就是说：任何持有 MCP
令牌的账号「查了什么、查了多少次、**是否开了明文模式**」，事后完全无法追溯。

本迁移补上这张表，并**对齐既有 5 张 append-only 审计表**的范式（contract_permission_audit /
library_permission_audit / commissioning_permission_audit / numbering_template_audit /
user_admin_audit）—— 不另起一套。

覆盖工具（`tool` 取值）
----------------------
kb_search / kb_search_chunks / kb_resolve_entity / kb_get_file / kb_get_chunk
⚠️ 本行只是**历史快照**（迁移不回改）：唯一真源 = `app/models/mcp_audit.py::MCP_AUDIT_TOOLS`
—— `app/routers/audits.py::_VALID_MCP_TOOL` 直接引用它，DB 的 CheckConstraint 也由它生成。
真源日后加新工具时本注释会过时，属**预期**，以真源为准。
刻意**不含** kb_health / kb_list_trees：它们只给健康状态与树清单、不读内容。

结构取舍
--------
1. `actor_id` → `users.id` 用**默认 RESTRICT**（判据「指向操作人 → RESTRICT」，与
   contract_permission_audit / numbering_template_audit 同策略）⇒ 本表须在 `users` **之前**清空，
   已登记进 `app/seed.py::_RESET_TABLES`。
2. `query_text` **记检索词原文**（用户 2026-09-23 拍板）—— 审计要能回答「谁在搜什么」，
   可见性由 admin-only 端点把住。⚠️ **只落检索词与计数，绝不落命中内容**。
3. `include_plaintext` 落「本次是否走明文模式」—— 明文访问面是审计里最该有的一项。

双路一致性
----------
- 新建库：`init_db` 的 `Base.metadata.create_all` 依 models 定义建表（无需裸 DDL）。
- 存量库：本迁移建表；**幂等**（表已存在即跳过，可反复 upgrade）。
  迁移链 head 检查：upgrade 后 `python -m alembic heads` 应为单一 head。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "4640e2f5371c"
down_revision: Union[str, None] = "c0f1a2b3d4e5"  # 0060 存量分类脏值（UI 占位文本）幂等清理
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "mcp_search_audit"
_TOOLS_CHECK = (
    "tool IN ('kb_search','kb_search_chunks','kb_resolve_entity',"
    "'kb_get_file','kb_get_chunk')"
)


def upgrade() -> None:
    conn = op.get_bind()
    insp = sa.inspect(conn)
    if TABLE in insp.get_table_names():
        return  # 幂等：新建库已由 init_db 建好，存量库才走下面
    op.create_table(
        TABLE,
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("actor_id", sa.Integer(), nullable=False),
        sa.Column("tool", sa.String(32), nullable=False),
        sa.Column("query_text", sa.String(500), nullable=True),
        sa.Column("filters", sa.String(300), nullable=True),
        sa.Column("target_file_id", sa.Integer(), nullable=True),
        sa.Column("target_seq", sa.Integer(), nullable=True),
        sa.Column("hit_count", sa.Integer(), nullable=True),
        sa.Column(
            "include_plaintext",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("false"),
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        # 约束 / 索引名与 app/models/mcp_audit.py 的 name= 逐字一致
        # ⇒ 保证「迁移建的库」与「init_db 建的库」结构收敛（对象差分守卫会比对）
        sa.ForeignKeyConstraint(
            ["actor_id"], ["users.id"], name="fk_mcp_search_audit_actor_users"
        ),
        sa.CheckConstraint(_TOOLS_CHECK, name="ck_mcp_search_audit_tool"),
    )
    op.create_index("ix_msa_tool_id", TABLE, ["tool", "id"])
    op.create_index("ix_msa_actor_id", TABLE, ["actor_id", "id"])


def downgrade() -> None:
    op.drop_index("ix_msa_actor_id", table_name=TABLE)
    op.drop_index("ix_msa_tool_id", table_name=TABLE)
    op.drop_table(TABLE)
