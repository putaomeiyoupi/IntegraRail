"""0030 供应商付款增加「对应请款」外键（2026-09-04）

背景
----
与供货侧 b0cab（supply_collections.pricing_apply_id）对称：供应商付款须关联到具体的
计价申请记录（对应请款），以支持「付款金额 ≤ 期数待付款金额」上限校验、按所选期数
对应设备占比分摊、以及计价申请记录上展示「已付款/待付款」金额。

口径约定
--------
- 列：INTEGER nullable（存量付款无对应请款，允许 NULL，仅新建付款必填）。
- 外键：fk_purchase_payments_pricing_apply_id → purchase_pricing_applies(id) ON DELETE SET NULL，
  与供货侧 fk_supply_collections_pricing_apply_id 对称。
- 索引：ix_purchase_payments_pricing_apply_id，与模型 index=True 声明一致（列表按
  pricing_apply_id 聚合已付款金额的查询需要）。
- 迁移 0030 挂在 0029（c3d4e5f6a7b8）之后。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "d4e5f6a7b8c9"
down_revision: Union[str, None] = "c3d4e5f6a7b8"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # 添加 pricing_apply_id 字段到 purchase_payments 表
    op.add_column(
        "purchase_payments",
        sa.Column("pricing_apply_id", sa.Integer(), nullable=True),
    )
    # 添加外键约束
    op.create_foreign_key(
        "fk_purchase_payments_pricing_apply_id",
        "purchase_payments",
        "purchase_pricing_applies",
        ["pricing_apply_id"],
        ["id"],
        ondelete="SET NULL",
    )
    # 与模型 index=True 声明一致：列表按 pricing_apply_id 聚合已付款金额需此索引
    op.create_index(
        "ix_purchase_payments_pricing_apply_id",
        "purchase_payments",
        ["pricing_apply_id"],
    )


def downgrade() -> None:
    op.drop_index("ix_purchase_payments_pricing_apply_id", table_name="purchase_payments")
    op.drop_constraint(
        "fk_purchase_payments_pricing_apply_id",
        "purchase_payments",
        type_="foreignkey",
    )
    op.drop_column("purchase_payments", "pricing_apply_id")
