"""位置树 · 位置编码项目内唯一（2026-12-16，R-0412 续）

`commissioning_locations` 同一 `project_id` 下 `code` 非空时唯一：
部分唯一索引 `uq_cl_project_code(project_id, code) WHERE code IS NOT NULL`
（可空列：NULL 不参与唯一比较；旧空串由业务层规范化/查重）。业务层先查重给 400，
索引作并发兜底。无数据回填；若存量已有重复 code 迁移会失败，须先人工消歧。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0040_location_code_unique"
down_revision: Union[str, None] = "0039_device_location"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(sa.text(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_cl_project_code "
        "ON commissioning_locations (project_id, code) WHERE code IS NOT NULL"
    ))


def downgrade() -> None:
    op.execute(sa.text("DROP INDEX IF EXISTS uq_cl_project_code"))
