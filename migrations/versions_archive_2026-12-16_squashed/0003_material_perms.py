# -*- coding: utf-8 -*-
"""物资主数据权限码回填（R-0291 P0）。

背景
----
物资端点原先寄生在 `parties.py` 且共用 `party:read` / `party:write`；2026-12-02 起
改为独立模块 + 独立权限码 `material:read` / `material:write`。新库由 seed 直接写入
完整权限集，但**存量库**的账号与权限模板里只有旧码 ⇒ 若不回填，上线当天所有人
打开物资页都会 403 / 看不到编辑按钮。

回填口径（与 PLAN 文档 §4.3 一致）
----------------------------------
- 持有 `party:read`   → 补 `material:read`
- 持有 `party:write`  → 补 `material:write`
- `admin`             → 两个码都补（管理员持有全部目录码，不依赖旧码判定）

幂等：`NOT permissions @> '["material:read"]'` 保证重复执行不会产生重复元素。

⚠️ 只加不删：本迁移不撤销 `party:*`，过渡期两者并存；下个 minor 再单独清理。

Revision ID: 0003_material_perms
Revises: d5a1b7c9f2e4
Create Date: 2026-12-02
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0003_material_perms"
down_revision: Union[str, None] = "d5a1b7c9f2e4"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _grant(table: str, source_code: str, target_code: str) -> None:
    """给持有 source_code 的行补 target_code（幂等）。"""
    src = f'["{source_code}"]'
    dst = f'["{target_code}"]'
    op.execute(sa.text(
        f"UPDATE {table} "
        f"SET permissions = COALESCE(permissions, '[]'::jsonb) || '{dst}' "
        f"WHERE permissions @> '{src}' "
        f"  AND NOT permissions @> '{dst}'"
    ))


def upgrade() -> None:
    _grant("users", "party:read", "material:read")
    _grant("users", "party:write", "material:write")
    _grant("permission_templates", "party:read", "material:read")
    _grant("permission_templates", "party:write", "material:write")

    op.execute(sa.text(
        "UPDATE users "
        "SET permissions = COALESCE(permissions, '[]'::jsonb) "
        "                  || '[\"material:read\",\"material:write\"]'::jsonb "
        "WHERE username = 'admin' "
        "  AND NOT permissions @> '[\"material:write\"]'::jsonb"
    ))


def downgrade() -> None:
    for table in ("users", "permission_templates"):
        for code in ("material:read", "material:write"):
            op.execute(sa.text(
                f"UPDATE {table} "
                f"SET permissions = ("
                f"  SELECT COALESCE(jsonb_agg(elem), '[]'::jsonb) "
                f"  FROM jsonb_array_elements(COALESCE(permissions, '[]'::jsonb)) AS elem "
                f"  WHERE elem <> '\"{code}\"'::jsonb"
                f") "
                f"WHERE permissions @> '[\"{code}\"]'"
            ))
