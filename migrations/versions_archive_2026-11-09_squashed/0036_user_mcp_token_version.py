"""0036 用户 MCP 令牌独立版本列（D-20 bugfix，2026-09-06）

背景
----
D-20 初版把「MCP 服务令牌签发/重置」复用了 ``users.token_version``（version+1 全废旧令牌）。
缺陷：给当前登录账号签发 MCP 令牌会把它主会话一并作废 → 操作者当场登出（实测反馈）。

本迁移为 ``users`` 增加 ``mcp_token_version``（INTEGER NOT NULL DEFAULT 0，独立版本号）：
- MCP 令牌的 ``ver`` 改用该列 → 签发/重置 MCP 只加本列，**不再影响主/媒体令牌**（不误踢登录）；
- 改密 / 管理员重置密码时 ``token_version`` 与 ``mcp_token_version`` **同时 +1** →
  账号凭据变化后旧 MCP 令牌也作废（安全联动，防泄露账号的旧 MCP 令牌继续可用）；
- 存量用户落 0；升级前签发、payload 不带 ver 或 ver=0 的 MCP 令牌按 0 比对兼容。

init_db 裸 DDL 路径同步补列（app/database.py「通用列补充」块）。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "e7f9a1b3c5d7"
down_revision: Union[str, None] = "d6b4f8a2c9e1"  # 0035 attachment content_text
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ⚠️ DEFAULT 0 与 models 侧 server_default=text("0") 保持一致（新建库/迁移库结构统一）
    op.add_column(
        "users",
        sa.Column(
            "mcp_token_version",
            sa.Integer(),
            nullable=False,
            server_default=sa.text("0"),
        ),
    )


def downgrade() -> None:
    op.drop_column("users", "mcp_token_version")
