"""0040 冻结单维化：分类维度冻结废除（v2.3，2026-09-08）

背景：v2.3 冻结语义（用户拍板）——冻结/滞留只作用于宿主叶子的**直接资源**：
- 项目树：宿主叶子节点加子层 → 直接设备冻结（frozen_node，唯一冻结维度）；
- 分类树：宿主叶子分类加子层 → 只滞留该分类下的**模板**（模板冻结：不可再生成，
  可迁移叶子恢复）；**不再冻结设备**（v2.2 的 frozen_cat 设备冻结被推翻）。

upgrade：存量清理——
- frozen_cat 恒清零（此前 v2.2 分类加子层置位的设备全部解冻：jhx/让同 3 台、
  123123x/234234234 6 台等演示/实测数据）；
- 汇总位收敛 is_frozen = frozen_node；frozen_at 仅 frozen_node 保留（无节点冻结则置空）。

down：数据不可逆（frozen_cat 历史归因已被清除），降级后分类维度冻结不再可恢复，
frozen_cat 列保留（恒 false），与 0038/0039 结构兼容。
"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "5e6f7a8b9c0d"
down_revision: Union[str, None] = "9a8b7c6d5e4f"  # 0039 设备 items 快照
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "UPDATE devices SET"
        "  frozen_cat = false,"
        "  is_frozen = frozen_node,"
        "  frozen_at = CASE WHEN frozen_node THEN frozen_at ELSE NULL END"
        " WHERE frozen_cat OR is_frozen <> frozen_node"
    )


def downgrade() -> None:
    # 语义不可逆：v2.3 起 frozen_cat 恒 false，分类维度冻结不再有业务触发源。
    # 不做任何 DDL（列结构保留），仅此占位。
    pass
