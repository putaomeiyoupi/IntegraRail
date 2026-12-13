"""0042 模板不再保存编号/命名参数：删 commissioning_templates 四列（v2.5，2026-09-08）

背景：v2.5 语义（用户拍板）——「流水起始数字 / 编号固定前缀 / 流水宽度 / 设备名称规则」
四项只在「批量生成设备」弹窗作为**纯生成入参**填写，模板**不保存**（顺承 v2.1.2 快照：
设备 code/name 生成瞬间填好，建成后与模板无关；模板侧留参数无任何再作用）。
默认安装位置（default_install_location）保留在模板。

upgrade：DROP 四列。存量旧模板：本次迁移后 read/update 自然不带四字段；
下次按旧模板批量生成时需在弹窗重填（前端已无模板回退）。

down：重新 ADD 四列（Nullable + 默认空，兼容旧代码读取；不回填——原值已随 DROP 丢弃）。
"""
from typing import Sequence, Union

from alembic import op


# revision identifiers, used by Alembic.
revision: str = "6c7d8e9f0a1b"
down_revision: Union[str, None] = "f5e6d7c8b9a0"  # 0041 调试前置条件
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE commissioning_templates"
        " DROP COLUMN no_prefix,"
        " DROP COLUMN no_start,"
        " DROP COLUMN no_length,"
        " DROP COLUMN device_name_pattern"
    )


def downgrade() -> None:
    op.execute(
        "ALTER TABLE commissioning_templates"
        " ADD COLUMN no_prefix VARCHAR(50),"
        " ADD COLUMN no_start INTEGER,"
        " ADD COLUMN no_length INTEGER,"
        " ADD COLUMN device_name_pattern VARCHAR(200)"
    )
