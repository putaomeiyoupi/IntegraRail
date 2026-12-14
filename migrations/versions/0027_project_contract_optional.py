"""项目与供货合同解耦：`project_nodes.contract_id` 改为可空。

背景（2026-12-13，使用者订正）：R-0291 P3-B 曾定「有合同才有项目」，把
`project_nodes.contract_id` 做成 NOT NULL。但调试对象比合同宽 —— 内部研发、改造、
维保、框架外试点项目本来就没有供货合同；逼着挂一份合同会污染合同侧的归属与客户快照，
也会让「实物码 ↔ 调试设备」这类按项目绑定的能力在无合同项目上直接不可用。

本迁移只放开约束，不动数据：
- 已有行全部有合同（历史强绑定保证），`nullable=True` 对存量无副作用；
- 下游「项目领用出库」改为**有合同才写资产合同/客户快照**，无合同只落项目节点。

downgrade 会尝试恢复 NOT NULL；若届时库里已有无合同项目会失败 —— 这是刻意的：
「无合同项目」一旦存在，回退到强绑定必须先人工决定这些项目挂哪份合同，不能静默丢弃关联。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0027_project_contract_optional"
down_revision: Union[str, None] = "0026_drop_unit_conversion"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.alter_column("project_nodes", "contract_id", existing_type=sa.Integer(), nullable=True)


def downgrade() -> None:
    op.alter_column("project_nodes", "contract_id", existing_type=sa.Integer(), nullable=False)
