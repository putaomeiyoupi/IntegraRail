"""0041 调试前置条件：模板 + 设备 preconditions JSONB 快照列（v2.4，2026-09-08）

背景：v2.4 语义（用户拍板「展示勾选不计分」）——模板在调试项前可录 0~n 条
「调试前置条件」（行样式同调试项，JSONB [{name, remark?}]）；批量生成设备时随快照
复制到 devices.preconditions；调试提交前 UI 先逐条勾选「确认」（纯展示确认门禁），
**不计入「全项通过」推导、不随记录落库、不进历史明细**。

upgrade：
- commissioning_templates 加 preconditions（NOT NULL DEFAULT '[]'）；
- devices 加 preconditions（NOT NULL DEFAULT '[]'）；
- 存量回填：template_id 非空且前置为空的设备 ← 当前模板 preconditions
  （与 0039 items 回填同款；老模板无前置则保持空）。

down：drop 两列（JSONB 内容可再生/本列不影响既有调试数据）。
"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "f5e6d7c8b9a0"
down_revision: Union[str, None] = "5e6f7a8b9c0d"  # 0040 冻结单维化
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE commissioning_templates"
        " ADD COLUMN preconditions JSONB NOT NULL DEFAULT '[]'::jsonb"
    )
    op.execute(
        "ALTER TABLE devices ADD COLUMN preconditions JSONB NOT NULL DEFAULT '[]'::jsonb"
    )
    op.execute(
        "UPDATE devices d SET preconditions = COALESCE(t.preconditions, '[]'::jsonb)"
        " FROM commissioning_templates t"
        " WHERE d.template_id = t.id AND d.preconditions = '[]'::jsonb"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE commissioning_templates DROP COLUMN preconditions")
    op.execute("ALTER TABLE devices DROP COLUMN preconditions")
