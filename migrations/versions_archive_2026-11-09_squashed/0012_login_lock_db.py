"""0012 登录锁 DB 持久化（第6项-③）

- users 加 `login_fail_count INTEGER NOT NULL DEFAULT 0`、`locked_until TIMESTAMPTZ NULL`
  —— 账户级锁号从进程内 dict 迁移到 DB，多 worker/多实例共享。
- 新建 `ip_login_failures` 表（滑动窗口计数，每次失败插一行）+ (ip, failed_at) 索引。
"""
from alembic import op
import sqlalchemy as sa

revision = "c3d5e7f9a1b2"
down_revision = "b2c4d6e8f0a1"


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("login_fail_count", sa.Integer(), nullable=False, server_default=sa.text("0")),
    )
    op.add_column(
        "users",
        sa.Column("locked_until", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_table(
        "ip_login_failures",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("ip", sa.String(length=64), nullable=False),
        sa.Column(
            "failed_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.text("now()"),
        ),
    )
    op.create_index("ix_ip_login_failures_ip_time", "ip_login_failures", ["ip", "failed_at"])
    op.create_index("ix_ip_login_failures_ip", "ip_login_failures", ["ip"])
    op.create_index("ix_ip_login_failures_failed_at", "ip_login_failures", ["failed_at"])


def downgrade() -> None:
    op.drop_index("ix_ip_login_failures_failed_at", table_name="ip_login_failures")
    op.drop_index("ix_ip_login_failures_ip", table_name="ip_login_failures")
    op.drop_index("ix_ip_login_failures_ip_time", table_name="ip_login_failures")
    op.drop_table("ip_login_failures")
    op.drop_column("users", "locked_until")
    op.drop_column("users", "login_fail_count")
