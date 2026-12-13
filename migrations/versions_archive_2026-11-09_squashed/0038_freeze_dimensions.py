"""0038 设备冻结拆双维度（v2.2，2026-09-08）

背景：v2.2 冻结语义由「仅分类维度触发 + 单一 is_frozen」升级为「双维度独立」：
- frozen_node：项目树维度冻结（宿主 project_node 已加子层）
- frozen_cat ：分类树维度冻结（宿主 commissioning_category 已加子层）
- is_frozen 保留为汇总位（= frozen_node OR frozen_cat），由业务层同一 UPDATE 同步维护。

存量回填（upgrade）：现有 is_frozen=true 的设备按其宿主「当前是否非叶子」归因——
- 宿主已恢复叶子（旧版删子层/迁移未解冻的历史）→ 该维度不置位 → 汇总位自愈解冻；
- 宿主仍非叶子 → 对应维度置位、继续冻结。

down：仅删两列（is_frozen 保留原语义）。注意：降级后无法还原「哪一维冻结」，属预期丢失。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "f2a3b4c5d6e8"
down_revision: Union[str, None] = "a1b2c3d4e5f7"  # 0037 commissioning
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _add_columns() -> None:
    op.add_column("devices", sa.Column(
        "frozen_node", sa.Boolean(), nullable=False, server_default=sa.text("false")))
    op.add_column("devices", sa.Column(
        "frozen_cat", sa.Boolean(), nullable=False, server_default=sa.text("false")))


def upgrade() -> None:
    _add_columns()
    # 存量归因：维度位 = 宿主当前非叶子 AND 原冻结；随后汇总位/时间自愈
    op.execute(
        "UPDATE devices d SET"
        "  frozen_node = (EXISTS (SELECT 1 FROM project_nodes c"
        "                   WHERE c.parent_id = d.project_node_id)) AND d.is_frozen,"
        "  frozen_cat  = (EXISTS (SELECT 1 FROM commissioning_categories c"
        "                   WHERE c.parent_id = d.category_id)) AND d.is_frozen"
    )
    op.execute(
        "UPDATE devices SET is_frozen = (frozen_node OR frozen_cat),"
        " frozen_at = CASE WHEN (frozen_node OR frozen_cat) THEN frozen_at ELSE NULL END"
        " WHERE is_frozen <> (frozen_node OR frozen_cat)"
    )


def downgrade() -> None:
    op.drop_column("devices", "frozen_cat")
    op.drop_column("devices", "frozen_node")
