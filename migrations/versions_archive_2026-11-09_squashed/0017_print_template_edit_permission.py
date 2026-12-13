"""0017 新增「打印模板编辑」权限码（数据回填 admin）

- 权限码 ``print_template_edit`` 已在 app/permissions.py::_CATALOG 登记，
  本迁移只做**存量数据回填**：给 username='admin' 的 users 行补齐该码。
- 新建库不受影响：seed 的 admin 默认权限 = list(PERMISSIONS.keys())，天然包含。
- 仅当数组中缺失时才追加（NOT permissions @> ... 防御），幂等可重放。
- downgrade 把 admin 数组中的该码移除（用 jsonb - text 数组语义）。
- admin 权限不可编辑由路由层 PROTECTED_ADMIN_USERNAME 强制，无需在此处理。
"""
from alembic import op

revision = "c7d8e9f0a1b2"
down_revision = "a1b2c3d4e5f6"
branch_labels = None
depends_on = None

_CODE = "print_template_edit"


def upgrade() -> None:
    op.execute(
        f"UPDATE users SET permissions = permissions || '[\"{_CODE}\"]'::jsonb "
        f"WHERE username = 'admin' AND NOT (permissions @> '[\"{_CODE}\"]'::jsonb)"
    )


def downgrade() -> None:
    op.execute(
        f"UPDATE users SET permissions = permissions - '{_CODE}'::text "
        f"WHERE username = 'admin'"
    )
