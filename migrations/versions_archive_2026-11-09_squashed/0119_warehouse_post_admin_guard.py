# -*- coding: utf-8 -*-
"""0119：warehouse:post 回填的“admin 是否存在”显式守卫（只读，不改 schema）。

背景
----
0118 的 `_COUNT_MISSING` 只统计「admin 行存在但缺码」的数量：
- admin 行不存在时该计数同样是 0 ⇒ 自检看起来“通过”，实际什么都没回填；
- 新库在 `alembic upgrade` 阶段尚未执行 `app.seed`，本就没有 admin，
  所以 0118 在新库上静默 no-op 是**正常流程**，不能因此让迁移失败。

本迁移只做一件事：把「没有 admin」与「回填成功」显式区分开。
- 无 admin：打印明确提示后放行（新库随后由 seed 创建 admin 并带全部权限）；
- 有 admin 但缺 warehouse:post：抛 RuntimeError（与 0118 的自检口径一致）。

只读、幂等；downgrade 为 no-op。
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "a7f2c9e41b6d"
down_revision: str = "d5b8c2a71f04"
branch_labels = None
depends_on = None

_ADMIN_USERNAME = "admin"
_CODES_JSON = '["warehouse:post"]'

_COUNT_ADMIN = sa.text(
    "SELECT COUNT(*) FROM users WHERE username = :username"
)
_COUNT_MISSING = sa.text(
    f"""
    SELECT COUNT(*)
      FROM users
     WHERE username = '{_ADMIN_USERNAME}'
       AND NOT (COALESCE(permissions, '[]'::jsonb) @> '{_CODES_JSON}'::jsonb)
    """
)


def upgrade() -> None:
    bind = op.get_bind()
    admin_count = bind.execute(
        _COUNT_ADMIN, {"username": _ADMIN_USERNAME}
    ).scalar_one()
    if not admin_count:
        print(
            "[0119] 未找到内置管理员 admin：0118 的 warehouse:post 回填未执行。"
            "新库将由 seed 创建 admin 并带全部权限；存量库若 admin 被改名，"
            "请人工授予 warehouse:post（本迁移不改任何数据）。"
        )
        return

    missing = bind.execute(_COUNT_MISSING).scalar_one()
    if missing:
        raise RuntimeError(
            "[0119] 内置管理员仍缺 warehouse:post —— 0118 回填未生效。"
            "请检查 users.permissions 是否为合法 JSONB 数组；迁移已整体回滚。"
        )


def downgrade() -> None:
    """只读守卫，无数据可回退。"""
