"""0021 用户权限模板表（permission_templates）

- 用户权限模板：把常用权限组合（商务/采购/财务/只读 等）存成可复用模板，
  新建用户时下拉选择即填充权限矩阵，免去逐项勾选；支持自定义模板增删改。
- 模板语义为**快照**：新建用户时把模板权限复制进 users.permissions，之后
  模板修改**不影响**已建用户（无引用关系）——与「去角色化」架构一致。
- is_system=true 为系统内置模板（seed 预置，不可删除/改名，权限可调整）；
  is_system=false 为管理员自定义模板。
- name 唯一；permissions 与 users.permissions 同口径（JSONB 字符串数组，
  去重 + 白名单 + 字典序，由路由层 normalize_permissions() 保证）。
- updated_at 由 0013 的 set_updated_at() 函数 + 本表 BEFORE UPDATE 触发器
  自动维护；init_db 双路清单见 app/database.py::_AUDIT_UPDATED_AT_TABLES。
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "f6e5d4c3b2a1"
down_revision = "f0e1d2c3b4a5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "permission_templates",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("name", sa.String(50), nullable=False, unique=True),
        sa.Column("description", sa.String(200), nullable=False, server_default=sa.text("''")),
        sa.Column(
            "permissions", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")
        ),
        sa.Column("is_system", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_permission_templates_name", "permission_templates", ["name"])
    op.execute(
        "CREATE TRIGGER trg_permission_templates_updated_at BEFORE UPDATE ON permission_templates "
        "FOR EACH ROW EXECUTE FUNCTION set_updated_at()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_permission_templates_updated_at ON permission_templates")
    op.drop_index("ix_permission_templates_name", table_name="permission_templates")
    op.drop_table("permission_templates")
