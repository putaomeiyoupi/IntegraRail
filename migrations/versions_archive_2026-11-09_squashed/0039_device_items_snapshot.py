"""0039 设备调试项快照 items + 模板外键改 SET NULL（v2.1.2，2026-09-08）

背景：v2.1.2 把「模板 items = 活引用」修正为「生成即快照」语义：
- 用模板批量生成设备时，把模板 items 复制为设备自身 items 快照；
- 此后模板的增/改/删均不影响已生成设备（提交轮次/修订的项校验与取名以设备快照为准，
  历史每轮 commissioning_record_items 本就是快照）；
- 模板删除不再被「已生成设备」阻断：devices.template_id 外键改 ON DELETE SET NULL
  （删模板后来源置空，设备靠 items 快照照常调试）。

存量回填（upgrade）：devices.template_id 非空且 items 为空的行，回填其模板当前 items
（对既有设备而言「生成时快照」不可考，以回填时刻模板 items 为准——模板此后改动不再波及）。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "9a8b7c6d5e4f"
down_revision: Union[str, None] = "f2a3b4c5d6e8"  # 0038 冻结双维度
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 1) 调试项快照列（NOT NULL 默认空数组；手工建档设备保持空）
    op.add_column("devices", sa.Column(
        "items", sa.dialects.postgresql.JSONB(), nullable=False,
        server_default=sa.text("'[]'::jsonb")))
    # 2) 存量回填：template_id 非空且快照为空的设备 ← 其模板当前 items
    op.execute(
        "UPDATE devices d SET items = COALESCE(t.items, '[]'::jsonb)"
        " FROM commissioning_templates t"
        " WHERE d.template_id = t.id AND d.items = '[]'::jsonb"
    )
    # 3) 模板外键：RESTRICT → SET NULL（删除模板不再被已生成设备阻断）
    op.drop_constraint("fk_d_template", "devices", type_="foreignkey")
    op.create_foreign_key(
        "fk_d_template", "devices", "commissioning_templates",
        ["template_id"], ["id"], ondelete="SET NULL")


def downgrade() -> None:
    # 外键改回 RESTRICT（恢复「有设备禁删模板」的数据库层保护）
    op.drop_constraint("fk_d_template", "devices", type_="foreignkey")
    op.create_foreign_key(
        "fk_d_template", "devices", "commissioning_templates",
        ["template_id"], ["id"], ondelete="RESTRICT")
    op.drop_column("devices", "items")
