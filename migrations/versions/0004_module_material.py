# -*- coding: utf-8 -*-
"""物资主数据准入码回填（R-0291）。

背景
----
2026-12-02 P0 把物资端点从 `parties.py` 拆出并新增 `material:read` / `material:write`，
但当时**没有准入码**；而其余四个模块都是「module 准入 + 层 2 权限」两层结构。
缺准入层会产生两种畸形组合：

- 有 `material:read`、无 `module:contract` ⇒ 有权限但进不了门户（用不上）；
- 有 `module:contract`、无 `material:read` ⇒ 进得去但物资页 403。

本迁移与 `permissions.py` 新增的 `module:material` 配套：给持有 `material:read`
的账号与权限模板补准入码，使其在「有层 2 就必须有准入」的校验（`assert_module_admission`）
下仍然自洽。新库由 seed 直接写入完整集合，无需本迁移。

幂等：`NOT permissions @> '["module:material"]'`。

Revision ID: 0004_module_material
Revises: 0003_material_perms
Create Date: 2026-12-02
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0004_module_material"
down_revision: Union[str, None] = "0003_material_perms"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

MOD = '["module:material"]'
DEP = '["material:read"]'


def upgrade() -> None:
    for table in ("users", "permission_templates"):
        op.execute(sa.text(
            f"UPDATE {table} "
            f"SET permissions = COALESCE(permissions, '[]'::jsonb) || '{MOD}' "
            f"WHERE permissions @> '{DEP}' "
            f"  AND NOT permissions @> '{MOD}'"
        ))
    op.execute(sa.text(
        "UPDATE users "
        "SET permissions = COALESCE(permissions, '[]'::jsonb) || '[\"module:material\"]'::jsonb "
        "WHERE username = 'admin' "
        "  AND NOT permissions @> '[\"module:material\"]'::jsonb"
    ))


def downgrade() -> None:
    for table in ("users", "permission_templates"):
        op.execute(sa.text(
            f"UPDATE {table} "
            f"SET permissions = ("
            f"  SELECT COALESCE(jsonb_agg(elem), '[]'::jsonb) "
            f"  FROM jsonb_array_elements(COALESCE(permissions, '[]'::jsonb)) AS elem "
            f"  WHERE elem <> '\"module:material\"'::jsonb"
            f") "
            f"WHERE permissions @> '[\"module:material\"]'"
        ))
