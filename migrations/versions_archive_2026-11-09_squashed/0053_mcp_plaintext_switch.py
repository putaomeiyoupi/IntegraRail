"""0053 users 增加「MCP 明文读取开关」列（mcp_allow_plaintext）

背景
----
MCP server 是**对外**供料面：它把资料库正文交给外部 Agent。此前它读的是
``attachments.content_text`` —— 上传时抽取的**明文**快照（PII 未脱敏）。
2026-09-18 用户拍板：MCP **默认只供脱敏内容**（清洗块，PII 已替换为 ``[手机号]`` 等占位符）；
需要明文的账号须显式开启，且**开启能力本身**受权限码 ``mcp:plaintext`` 约束。

本迁移做什么
------------
``users`` 增 ``mcp_allow_plaintext BOOLEAN NOT NULL DEFAULT FALSE``。

设计要点
--------
- **默认 FALSE = 默认脱敏**（安全默认）。⚠️ 这意味着**存量库升级后 MCP 的返回内容会变**
  （明文 → 脱敏），属**有意的行为变更**，不是缺陷；需要明文的账号要显式走两步
  （先授予 ``mcp:plaintext`` 权限，再打开本开关）。
- **落点在 users 而非「令牌表」**：MCP 令牌是**无状态 JWT**（绑定 ``users.mcp_token_version``，
  签发新令牌即作废该账号旧令牌 ⇒ 每账号同时只有一枚有效令牌）。标志若写进 claims，
  改开关就必须**重签令牌**；存本列后**同一枚令牌字符串不变**，管理员改完下次调用即生效。
- **单靠本列不开明文**：运行时判定 = ``has_permission(user, 'mcp:plaintext') AND 本列``
  （见 ``app/mcp/auth.py::plaintext_allowed``）。撤销权限码即**自动失效**，
  无需回来逐个清理开关 —— 这是「双重判定」而非「单列直通」的原因。
- 非 FK、不参与任何唯一键；**无索引**（只按 user_id 逐行读，users 表本就极小）。

幂等性
------
``ADD COLUMN IF NOT EXISTS``（PG 原生支持，重复执行是 no-op），本迁移整体幂等。

与 `init_db` 的双真源
--------------------
生产 entrypoint = 先 alembic 再 init_db 取并集；本迁移对应
``app/database.py::init_db`` 侧同步补一条 ``ADD COLUMN IF NOT EXISTS``
（存量库只跑过 create_all 时兜底，否则读取该列会 UndefinedColumnError）。
一致性由 ``tests/api/test_alembic_migration.py``（对象差分）钉住。
"""
from typing import Union

from alembic import op

revision: str = "f8b9c0d1e2f3"
down_revision: Union[str, None] = "e7a8b9c0d1e2"  # 0052 app_settings + 清洗管线调度
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None


def upgrade() -> None:
    # PG 11+ 对「带 DEFAULT 的 ADD COLUMN」不重写表，存量行直接读到 FALSE。
    op.execute(
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS mcp_allow_plaintext "
        "BOOLEAN NOT NULL DEFAULT FALSE"
    )


def downgrade() -> None:
    # 回滚会**丢失**已开启的明文授权标记（重新 upgrade 后全部回落 FALSE = 默认脱敏，属安全侧）。
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS mcp_allow_plaintext")
