"""0029 采购计价申请增加「无具体项目请款」标记（2026-09-04）

背景
----
与供货侧 0028 对称：采购合同也支持「无具体项目请款」玩法——有时只按一个含税金额整笔
请款，不挂具体设备明细。该笔请款在供应商付款时须在全合同范围内按各设备金额占比分摊
（与挂明细的普通计价申请「按所选期数对应设备占比」分摊口径不同）。为区分两种计价申请，
给 purchase_pricing_applies 增加 is_lump_sum 标记列。

口径约定
--------
- 列：BOOLEAN NOT NULL DEFAULT false，与供货侧 0028 及 repo 内既有 Boolean 列同形，
  保证 test_alembic_vs_init_db_schema_no_diff 通过。模型侧声明 server_default=text("false")，
  本迁移用 sa.text("false") 渲染同形文本（避免该 diff 测试误报 add_column）。
- 存量数据全部为普通计价申请（都挂明细），故默认值 false 即可，无需回填。
- 迁移 0029 挂在 0028（a2b3c4d5e6f7）之后。
"""
import sqlalchemy as sa

from alembic import op

revision = "c3d4e5f6a7b8"  # 0029
down_revision = "a2b3c4d5e6f7"  # 0028 之后
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "purchase_pricing_applies",
        sa.Column(
            "is_lump_sum",
            sa.Boolean(),
            nullable=False,
            # 与模型 server_default=text("false") 同形：create_all / alembic 两路都渲染成
            # DEFAULT false，避免 test_alembic_vs_init_db_schema_no_diff 误报结构差异。
            server_default=sa.text("false"),
        ),
    )


def downgrade():
    op.drop_column("purchase_pricing_applies", "is_lump_sum")
