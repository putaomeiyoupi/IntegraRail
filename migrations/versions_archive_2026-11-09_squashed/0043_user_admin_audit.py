"""0043 用户管理操作审计表（user_admin_audit，审计 P2-#2，2026-09-11）

背景
----
冻结类操作（合同权限 / 资料库权限 / 编号模板 / 调试授权）都各有一张 append-only 审计表，
唯独**用户管理本身全程不写审计**：建号、删号、改权限、重置密码在库里没有任何痕迹。
一个持有 ``user:manage`` 的账号可以给自己加满权限、把别人降权、或重置任意账号的密码
（等价于接管该账号），事后无法追溯是谁在什么时候做的。本迁移补上这张表。

覆盖动作（``action`` 取值，与 app/routers/auth_users.py 的端点一一对应）：
  create_user / update_user / reset_password / issue_mcp_token / delete_user
刻意**不含**本人改密（/auth/change-password）与自助登出：actor == target，
不具备「管理员越权」风险面，混进来只会淹没真正的管理动作。

两处关键结构取舍（勿照抄其它审计表）
------------------------------------
1. ``target_user_id`` 用 **ON DELETE SET NULL**（可空），**不是**像
   ``library_permission_audit.target_user_id`` 那样的普通 FK（= NO ACTION/RESTRICT）。
   理由：本表要审计的正是「删号」这个动作；若用 RESTRICT，删用户时会先撞本表 FK 而失败，
   把「删用户」变成「必须先删审计」，而审计是 append-only 不可删 —— 该账号将**永久删不掉**。
   SET NULL 让「对象消失、行留痕」，删除不被卡住。
2. 因此必须冗余 ``target_username`` 快照：id 被置空后，只有它能回答「当年删的是谁」。
   ``actor_id`` 仍用普通 FK（与 numbering_template_audit.actor_id 同策略）。
   判据：**指向操作人 → RESTRICT；指向被操作对象且该对象可能被物理删除 → SET NULL**
   （已写入 app/models.py 的外键策略注释块）。

``detail`` 存变更摘要 JSONB（如 ``{"fields": ["full_name"]}``、``{"is_active": false}``）；
**绝不落密码明文或哈希**。

双路一致性
----------
- 新建库：``init_db`` 的 ``Base.metadata.create_all`` 依 models 定义建表（无需裸 DDL）。
- 存量库：本迁移建表；``app/seed.py::_RESET_TABLES`` 已登记本表（须在 users 之前清空）。
  迁移链 head 检查：upgrade 后 ``python -m alembic heads`` 应为单一 head。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "b7c8d9e0f1a2"
down_revision: Union[str, None] = "6c7d8e9f0a1b"  # 0042 模板不再保存编号参数
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "user_admin_audit",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("actor_id", sa.Integer(), nullable=False),
        # 可空 + SET NULL：见模块 docstring 取舍 1（否则删号被本表 FK 卡死）
        sa.Column("target_user_id", sa.Integer(), nullable=True),
        sa.Column("target_username", sa.String(50), nullable=False),
        sa.Column("action", sa.String(24), nullable=False),
        sa.Column("detail", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
        # 约束名与 models.py 的 name= 逐字一致，保证「迁移库」与「新建库」结构收敛
        sa.ForeignKeyConstraint(
            ["actor_id"], ["users.id"], name="fk_user_admin_audit_actor_users"
        ),
        sa.ForeignKeyConstraint(
            ["target_user_id"],
            ["users.id"],
            name="fk_user_admin_audit_target_users",
            ondelete="SET NULL",
        ),
        sa.CheckConstraint(
            "action IN ('create_user','update_user','reset_password',"
            "'issue_mcp_token','delete_user')",
            name="ck_user_admin_audit_action",
        ),
    )
    # 审计查询中心两种主模式：按被操作用户回溯 / 按操作人回溯（均 id 倒序取最近 N 条）
    op.create_index(
        "ix_user_admin_audit_target_id", "user_admin_audit", ["target_user_id", "id"]
    )
    op.create_index(
        "ix_user_admin_audit_actor_id", "user_admin_audit", ["actor_id", "id"]
    )


def downgrade() -> None:
    op.drop_index("ix_user_admin_audit_actor_id", table_name="user_admin_audit")
    op.drop_index("ix_user_admin_audit_target_id", table_name="user_admin_audit")
    op.drop_table("user_admin_audit")
