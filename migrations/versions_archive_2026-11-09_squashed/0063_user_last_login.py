# -*- coding: utf-8 -*-
"""users 加「上次登录」两列（`R-0146` A1）

Revision ID: e2b3c4d5f6a7
Revises: d1a2b3c4e5f6
Create Date: 2026-09-26

为什么加：登录**成功**此前零留痕（失败有 `ip_login_failures`）⇒ 账号被盗用时无从察觉。
只留"最近一次"（不建登录历史表）：足够暴露"上次登录不是我"，且无保留策略负担。

⚠️ **幂等**：`ADD COLUMN IF NOT EXISTS` —— 历史库可能已由 `app/database.py` 的列自愈段先加过。
⚠️ **DDL 双真源**：alembic = schema 唯一真源（单跑即完整）；`init_db` 的同一对 `ALTER` 只服务
   历史库自愈。两处必须一起改（本迁移与 `database.py::init_db` 的 users 自愈段）。
"""
from alembic import op

revision = "e2b3c4d5f6a7"
down_revision = "d1a2b3c4e5f6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 可空、无默认值 ⇒ 存量行保持 NULL（"从未记录过"），不需要回填。
    op.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS last_login_at TIMESTAMPTZ")
    op.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS last_login_ip VARCHAR(64)")


def downgrade() -> None:
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS last_login_ip")
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS last_login_at")
