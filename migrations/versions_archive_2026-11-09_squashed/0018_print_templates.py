"""0018 打印模板表（print_templates）

- 打印管理-模板编辑的存储：config JSONB 存设计器导出的结构（zones/paper/style，
  不含底图），底图走 storage.py（bg_key 逻辑键），渲染端经 /uploads/{bg_key}?token= 读取。
- form=supply|purchase；print_content=order/arrival/transfer/pricing_log/collection/payment/qty_adjust；
  is_default 由路由层保证 (form, print_content) 内唯一。
- updated_at 由 0013 的 set_updated_at() 函数 + 本表 BEFORE UPDATE 触发器自动维护；
  init_db 双路清单见 app/database.py::_AUDIT_UPDATED_AT_TABLES（已同步加表）。
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "d0e1f2a3b4c5"
down_revision = "c7d8e9f0a1b2"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "print_templates",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("form", sa.String(20), nullable=False),
        sa.Column("print_content", sa.String(40), nullable=False),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("config", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("bg_key", sa.String(255), nullable=True),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_print_templates_form_content", "print_templates", ["form", "print_content"])
    op.create_index("ix_print_templates_created_by", "print_templates", ["created_by"])
    op.execute(
        "CREATE TRIGGER trg_print_templates_updated_at BEFORE UPDATE ON print_templates "
        "FOR EACH ROW EXECUTE FUNCTION set_updated_at()"
    )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_print_templates_updated_at ON print_templates")
    op.drop_index("ix_print_templates_created_by", table_name="print_templates")
    op.drop_index("ix_print_templates_form_content", table_name="print_templates")
    op.drop_table("print_templates")
