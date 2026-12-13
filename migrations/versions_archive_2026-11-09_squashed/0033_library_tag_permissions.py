"""0033 资料库标签级权限表（2026-09-05 标签 ACL）

背景
----
资料库三原则之一「权限管理基于标签」落地。用户拍板三项语义：
- 授权粒度 = 任意标签节点，作用域 = 该节点**及其全部子孙**（子树）；
- 文件判定 = 所有标签须通过（每个标签都须对用户放行才可见/可改；无标签文件开放）；
- 读 / 写分开授权。

两张表：
- ``user_library_permission``：授权行 (user_id, tag_id, access)。FK：user CASCADE
  （用户删除自动清权限）、tag RESTRICT（有授权行的标签不可直接删，须先在矩阵里收回，
  防误删静默丢权限）。仅存 grant，收回 = 删行；不留 deny。
- ``library_permission_audit``：变更审计（append-only）。tag_id 不建 FK：标签删除后
  历史审计仍可读（与 contract_permission_audit 同策略）。

只读端判定算法不落库（见 app/library_perm.py 单一真源）。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "9f3e7c1a5b8d"
down_revision: Union[str, None] = "f1a2b3c4d5e6"  # 0032 exclusive
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "user_library_permission",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("tag_id", sa.Integer(), nullable=False),
        sa.Column("access", sa.String(length=8), nullable=False),  # 'read' | 'write'
        sa.Column("granted_by", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"],
                                ondelete="CASCADE",
                                name="fk_ulp_user_id"),
        sa.ForeignKeyConstraint(["tag_id"], ["library_tags.id"],
                                ondelete="RESTRICT",
                                name="fk_ulp_tag_id"),
        sa.ForeignKeyConstraint(["granted_by"], ["users.id"],
                                name="fk_ulp_granted_by"),
        sa.UniqueConstraint("user_id", "tag_id", "access", name="uq_ulp_triple"),
        sa.CheckConstraint("access IN ('read', 'write')", name="ck_ulp_access"),
    )
    op.create_index("ix_user_library_permission_user_id",
                    "user_library_permission", ["user_id"])
    op.create_index("ix_user_library_permission_tag_id",
                    "user_library_permission", ["tag_id"])

    op.create_table(
        "library_permission_audit",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("actor_id", sa.Integer(), nullable=False),
        sa.Column("target_user_id", sa.Integer(), nullable=False),
        sa.Column("tag_id", sa.Integer(), nullable=True),  # clear_all 时为 None；无 FK
        sa.Column("access", sa.String(length=8), nullable=True),
        sa.Column("action", sa.String(length=20), nullable=False),
        sa.Column("source", sa.String(length=20), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["actor_id"], ["users.id"], name="fk_lpa_actor"),
        sa.ForeignKeyConstraint(["target_user_id"], ["users.id"], name="fk_lpa_target"),
        sa.CheckConstraint("action IN ('grant', 'revoke', 'clear_all')",
                           name="ck_lpa_action"),
        sa.CheckConstraint("source IN ('matrix', 'api')", name="ck_lpa_source"),
        sa.CheckConstraint("access IS NULL OR access IN ('read', 'write')",
                           name="ck_lpa_access"),
    )


def downgrade() -> None:
    op.drop_table("library_permission_audit")
    op.drop_index("ix_user_library_permission_tag_id", table_name="user_library_permission")
    op.drop_index("ix_user_library_permission_user_id", table_name="user_library_permission")
    op.drop_table("user_library_permission")
