"""supply_demand_matches.source 列 + CHECK 约束

为供需匹配增加结构化来源标识，支持区分「联动下单自动产生」「一键自动匹配」「手工建立」
三类来源，使后端可对联动来源(auto_ship)实施改删保护。

Revision ID: 4b8e2f7c1a3d
Revises: 3a1f7c2d9e4b
Create Date: 2026-08-21 03:25:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '4b8e2f7c1a3d'
down_revision: Union[str, None] = '3a1f7c2d9e4b'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 加列：nullable=True，既有数据留 NULL（按 manual 语义宽松处理，可改可删）。
    # 不设 server_default，避免给历史数据误打 auto_ship 标记。
    op.add_column(
        'supply_demand_matches',
        sa.Column('source', sa.String(length=20), nullable=True),
    )
    # CHECK 约束：PG 对 NULL 是 pass-through（NULL 不违反约束），既有 NULL 行不受影响。
    op.create_check_constraint(
        'supply_demand_matches_source_chk',
        'supply_demand_matches',
        "source IS NULL OR source IN ('auto_ship','auto_match','manual')",
    )
    # 历史数据按 note 回填来源：联动下单（note 含「系统自动生成」）→ auto_ship，
    # 一键自动匹配（note 为「自动匹配」）→ auto_match；其余（手工/未知）留 NULL。
    # 保证既有联动匹配同样受「不可改删」保护，而非宽松放行。
    op.execute(
        "UPDATE supply_demand_matches SET source = 'auto_ship' "
        "WHERE source IS NULL AND note LIKE '%系统自动生成%'"
    )
    op.execute(
        "UPDATE supply_demand_matches SET source = 'auto_match' "
        "WHERE source IS NULL AND note = '自动匹配'"
    )


def downgrade() -> None:
    op.drop_constraint('supply_demand_matches_source_chk', 'supply_demand_matches', type_='check')
    op.drop_column('supply_demand_matches', 'source')
