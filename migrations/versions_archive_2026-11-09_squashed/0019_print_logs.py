"""0019 打印日志表（print_logs）

- 每次「打印单据」生成签名二维码时落一条日志（审计 + 纸面二维码可反查）。
- qr_content 存签名 payload（合同号|单号|打印账号|时间到秒|4位随机数），不含签名段；
  签名 = HMAC-SHA256(payload) 截断，密钥由 JWT_SECRET 派生（仅服务端持有，见
  app/routers/print_templates.py::_qr_hmac）。
- append-only 审计表：**不设 updated_at**、不加 BEFORE UPDATE 触发器（数据只增不改），
  因此也不进 app/database.py::_AUDIT_UPDATED_AT_TABLES 清单。
"""
from alembic import op
import sqlalchemy as sa

revision = "e2f3a4b5c6d7"
down_revision = "d0e1f2a3b4c5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "print_logs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("contract_type", sa.String(10), nullable=False),   # supply | purchase
        sa.Column("contract_id", sa.Integer(), nullable=False),
        sa.Column("print_content", sa.String(40), nullable=False),   # order/arrival/transfer/...
        sa.Column("record_no", sa.String(80), nullable=True),        # 单号（SO-xxx/RC-xxx…）
        sa.Column("template_id", sa.Integer(), nullable=True),
        sa.Column("qr_content", sa.String(400), nullable=False),     # 签名 payload（不含签名段）
        sa.Column("created_by", sa.Integer(), nullable=True),        # 打印人（用户 id）
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
    )
    op.create_index("ix_print_logs_contract", "print_logs", ["contract_type", "contract_id"])
    op.create_index("ix_print_logs_created_at", "print_logs", ["created_at"])


def downgrade() -> None:
    op.drop_index("ix_print_logs_created_at", table_name="print_logs")
    op.drop_index("ix_print_logs_contract", table_name="print_logs")
    op.drop_table("print_logs")
