"""0037 调试管理板块（v2.1 定稿，2026-09-08）

设计蓝图：docs/system_design_commissioning.md v2.1（拍板定稿 14 项）。
纯新增 8 张表，不触碰任何既有表：

- project_nodes：项目树（任意深度，递归 parent_id；根=项目一级）
- commissioning_categories：系统分类树（每项目一棵，任意深度；project_id → 项目一级根）
- commissioning_templates：设备调试模板（挂分类树叶子；编号规则 + items 调试项 check-list）
- devices：设备 = 一张调试表格（挂 项目树叶子 × 分类树叶子；status∈{pending,passed,failed}，
  is_frozen 冻结标志；UNIQUE(project_node_id, category_id, code)）
- commissioning_records：调试记录 = 一轮提交（result 由全项推导；performed_by/performer_name 双轨；
  install_location NOT NULL）
- commissioning_record_items：逐项明细快照（UNIQUE(record_id,item_no)；record CASCADE）
- user_project_permission：项目树节点级 ACL 授权行（对齐 user_library_permission）
- commissioning_permission_audit：ACL 变更审计（append-only；node_id 不建 FK）

层级约定（与 v2.1 文档 §7 共享约定一致）：
- 冻结只由宿主加子层自动触发（业务层同事务 UPDATE is_frozen）；解冻=relocate ∪ 删子层回滚；
- PG 唯一约束对 parent_id IS NULL 不去重 → 树顶级重名须业务层 is_not_distinct_from 显式查重。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


# revision identifiers, used by Alembic.
revision: str = "a1b2c3d4e5f7"
down_revision: Union[str, None] = "e7f9a1b3c5d7"  # 0036 user mcp token version
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ---- 项目树（任意深度） ----
    op.create_table(
        "project_nodes",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("parent_id", sa.Integer(), nullable=True),
        sa.Column("code", sa.String(length=50), nullable=True),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("node_type", sa.String(length=50), nullable=True),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("remark", sa.Text(), nullable=True),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["parent_id"], ["project_nodes.id"],
                                ondelete="RESTRICT", name="fk_pn_parent"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], name="fk_pn_created_by"),
        sa.UniqueConstraint("parent_id", "name", name="uq_pn_parent_name"),
    )
    op.create_index("ix_project_nodes_parent_id", "project_nodes", ["parent_id"])
    op.create_index("ix_project_nodes_name", "project_nodes", ["name"])

    # ---- 系统分类树（每项目一棵） ----
    op.create_table(
        "commissioning_categories",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("parent_id", sa.Integer(), nullable=True),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("sort_order", sa.Integer(), nullable=False, server_default=sa.text("0")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("remark", sa.Text(), nullable=True),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["project_nodes.id"],
                                ondelete="RESTRICT", name="fk_cc_project"),
        sa.ForeignKeyConstraint(["parent_id"], ["commissioning_categories.id"],
                                ondelete="RESTRICT", name="fk_cc_parent"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], name="fk_cc_created_by"),
        sa.UniqueConstraint("project_id", "parent_id", "name", name="uq_cc_triple"),
    )
    op.create_index("ix_commissioning_categories_project_id",
                    "commissioning_categories", ["project_id"])
    op.create_index("ix_commissioning_categories_parent_id",
                    "commissioning_categories", ["parent_id"])
    op.create_index("ix_commissioning_categories_name",
                    "commissioning_categories", ["name"])

    # ---- 设备调试模板（挂分类树叶子；编号规则 + items 调试项） ----
    op.create_table(
        "commissioning_templates",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("category_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("no_prefix", sa.String(length=50), nullable=True),
        sa.Column("no_start", sa.Integer(), nullable=True),
        sa.Column("no_length", sa.Integer(), nullable=True),
        sa.Column("device_name_pattern", sa.String(length=200), nullable=True),
        sa.Column("default_install_location", sa.String(length=200), nullable=True),
        sa.Column("items", postgresql.JSONB(astext_type=sa.Text()),
                  nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("remark", sa.Text(), nullable=True),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["category_id"], ["commissioning_categories.id"],
                                ondelete="RESTRICT", name="fk_ct_category"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], name="fk_ct_created_by"),
        sa.UniqueConstraint("category_id", "name", name="uq_ct_cat_name"),
    )
    op.create_index("ix_commissioning_templates_category_id",
                    "commissioning_templates", ["category_id"])

    # ---- 设备（挂 项目树叶子 × 分类树叶子） ----
    op.create_table(
        "devices",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("project_node_id", sa.Integer(), nullable=False),
        sa.Column("category_id", sa.Integer(), nullable=False),
        sa.Column("template_id", sa.Integer(), nullable=True),
        sa.Column("code", sa.String(length=100), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=True),
        sa.Column("model", sa.String(length=100), nullable=True),
        sa.Column("serial_no", sa.String(length=100), nullable=True),
        sa.Column("install_location", sa.String(length=200), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False,
                  server_default=sa.text("'pending'")),
        sa.Column("is_frozen", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("frozen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("remark", sa.Text(), nullable=True),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["project_node_id"], ["project_nodes.id"],
                                ondelete="RESTRICT", name="fk_d_node"),
        sa.ForeignKeyConstraint(["category_id"], ["commissioning_categories.id"],
                                ondelete="RESTRICT", name="fk_d_category"),
        sa.ForeignKeyConstraint(["template_id"], ["commissioning_templates.id"],
                                ondelete="RESTRICT", name="fk_d_template"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], name="fk_d_created_by"),
        sa.UniqueConstraint("project_node_id", "category_id", "code", name="uq_d_node_cat_code"),
        sa.CheckConstraint("status IN ('pending', 'passed', 'failed')", name="ck_d_status"),
    )
    op.create_index("ix_devices_project_node_id", "devices", ["project_node_id"])
    op.create_index("ix_devices_category_id", "devices", ["category_id"])
    op.create_index("ix_devices_template_id", "devices", ["template_id"])
    op.create_index("ix_devices_status", "devices", ["status"])

    # ---- 调试记录（一轮提交；记录编号唯一） ----
    op.create_table(
        "commissioning_records",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("device_id", sa.Integer(), nullable=False),
        sa.Column("record_no", sa.String(length=50), nullable=False),
        sa.Column("performed_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.Column("performed_by", sa.Integer(), nullable=True),
        sa.Column("performer_name", sa.String(length=100), nullable=True),
        sa.Column("install_location", sa.String(length=200), nullable=False),
        sa.Column("result", sa.String(length=20), nullable=False),
        sa.Column("summary", sa.Text(), nullable=True),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"],
                                ondelete="CASCADE", name="fk_cr_device"),
        sa.ForeignKeyConstraint(["performed_by"], ["users.id"],
                                ondelete="RESTRICT", name="fk_cr_performed_by"),
        sa.ForeignKeyConstraint(["created_by"], ["users.id"], name="fk_cr_created_by"),
        sa.UniqueConstraint("record_no", name="uq_cr_record_no"),
        sa.CheckConstraint("result IN ('passed', 'failed')", name="ck_cr_result"),
    )
    op.create_index("ix_commissioning_records_device_id",
                    "commissioning_records", ["device_id"])
    op.create_index("ix_commissioning_records_performed_at",
                    "commissioning_records", ["performed_at"])
    op.create_index("ix_commissioning_records_performed_by",
                    "commissioning_records", ["performed_by"])

    # ---- 调试记录逐项明细（快照） ----
    op.create_table(
        "commissioning_record_items",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("record_id", sa.Integer(), nullable=False),
        sa.Column("item_no", sa.Integer(), nullable=False),
        sa.Column("item_name", sa.String(length=200), nullable=False),
        sa.Column("result", sa.String(length=20), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["record_id"], ["commissioning_records.id"],
                                ondelete="CASCADE", name="fk_cri_record"),
        sa.UniqueConstraint("record_id", "item_no", name="uq_cri_record_item"),
        sa.CheckConstraint("result IN ('passed', 'failed')", name="ck_cri_result"),
    )
    op.create_index("ix_commissioning_record_items_record_id",
                    "commissioning_record_items", ["record_id"])

    # ---- 项目树节点级 ACL 授权行 ----
    op.create_table(
        "user_project_permission",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.Integer(), nullable=False),
        sa.Column("node_id", sa.Integer(), nullable=False),
        sa.Column("access", sa.String(length=8), nullable=False),  # 'read' | 'write'
        sa.Column("granted_by", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"],
                                ondelete="CASCADE", name="fk_upp_user"),
        sa.ForeignKeyConstraint(["node_id"], ["project_nodes.id"],
                                ondelete="RESTRICT", name="fk_upp_node"),
        sa.ForeignKeyConstraint(["granted_by"], ["users.id"], name="fk_upp_granted_by"),
        sa.UniqueConstraint("user_id", "node_id", "access", name="uq_upp_triple"),
        sa.CheckConstraint("access IN ('read', 'write')", name="ck_upp_access"),
    )
    op.create_index("ix_user_project_permission_user_id",
                    "user_project_permission", ["user_id"])
    op.create_index("ix_user_project_permission_node_id",
                    "user_project_permission", ["node_id"])

    # ---- ACL 变更审计（append-only） ----
    op.create_table(
        "commissioning_permission_audit",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("actor_id", sa.Integer(), nullable=False),
        sa.Column("target_user_id", sa.Integer(), nullable=False),
        sa.Column("node_id", sa.Integer(), nullable=True),  # clear_all 时为 None；无 FK
        sa.Column("access", sa.String(length=8), nullable=True),
        sa.Column("action", sa.String(length=20), nullable=False),
        sa.Column("source", sa.String(length=20), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True),
                  server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["actor_id"], ["users.id"], name="fk_cpa_actor"),
        sa.ForeignKeyConstraint(["target_user_id"], ["users.id"], name="fk_cpa_target"),
        sa.CheckConstraint("action IN ('grant', 'revoke', 'clear_all')",
                           name="ck_cpa_action"),
        sa.CheckConstraint("source IN ('matrix', 'api')", name="ck_cpa_source"),
        sa.CheckConstraint("access IS NULL OR access IN ('read', 'write')",
                           name="ck_cpa_access"),
    )
    op.create_index("ix_cpa_node_time", "commissioning_permission_audit",
                    ["node_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_cpa_node_time", table_name="commissioning_permission_audit")
    op.drop_table("commissioning_permission_audit")
    op.drop_index("ix_user_project_permission_node_id", table_name="user_project_permission")
    op.drop_index("ix_user_project_permission_user_id", table_name="user_project_permission")
    op.drop_table("user_project_permission")
    op.drop_index("ix_commissioning_record_items_record_id",
                  table_name="commissioning_record_items")
    op.drop_table("commissioning_record_items")
    op.drop_index("ix_commissioning_records_performed_by",
                  table_name="commissioning_records")
    op.drop_index("ix_commissioning_records_performed_at",
                  table_name="commissioning_records")
    op.drop_index("ix_commissioning_records_device_id",
                  table_name="commissioning_records")
    op.drop_table("commissioning_records")
    op.drop_index("ix_devices_status", table_name="devices")
    op.drop_index("ix_devices_template_id", table_name="devices")
    op.drop_index("ix_devices_category_id", table_name="devices")
    op.drop_index("ix_devices_project_node_id", table_name="devices")
    op.drop_table("devices")
    op.drop_index("ix_commissioning_templates_category_id",
                  table_name="commissioning_templates")
    op.drop_table("commissioning_templates")
    op.drop_index("ix_commissioning_categories_name",
                  table_name="commissioning_categories")
    op.drop_index("ix_commissioning_categories_parent_id",
                  table_name="commissioning_categories")
    op.drop_index("ix_commissioning_categories_project_id",
                  table_name="commissioning_categories")
    op.drop_table("commissioning_categories")
    op.drop_index("ix_project_nodes_name", table_name="project_nodes")
    op.drop_index("ix_project_nodes_parent_id", table_name="project_nodes")
    op.drop_table("project_nodes")
