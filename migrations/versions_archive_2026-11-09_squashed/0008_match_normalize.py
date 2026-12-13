"""supply_demand_matches 归一化 + 看板查询部分索引

Phase A（2026-08-21）：
① 删除 legacy 兼容列 matched_qty —— 明细级/联动/自动匹配的「对应数量」已统一落到
   双列 supply_qty / purchase_qty（明细级两列写同一值），不再需要 matched_qty 冗余列；
   number_checks、options、dashboard 的 coalesce(sum(purchase_qty), sum(matched_qty))
   回退已全部改为 sum(purchase_qty)。
② source 归一为非空 + 服务端默认 'manual'，CHECK 收敛为严格版
   source IN ('auto_ship','auto_match','manual')（去掉 IS NULL 兜底，因为列已 NOT NULL）。
③ 索引归一：丢弃 0007 的 batch_id 单列索引 ix_supply_demand_matches_batch_id，
   改与 ORM 元数据一致地建 (supply_shipment_id, batch_id) 复合索引 ix_matches_shipment_batch；
   新增看板「未匹配量 / 联动下单」查询加速的部分索引 ix_shipments_kind_order（kind='order'）
   与 ix_po_contract_no_null（手工采购下单 supply_contract_no IS NULL）。

本迁移面向「从 0 开始的新库」语义；既有库若 source 有 NULL 行会先回填 'manual' 再置 NOT NULL，
matched_qty 列物理删除（数据已无依赖，双列完整保留）。

Revision ID: 8a2f4b6c9d1e
Revises: 7a2e5f8b3c4d
Create Date: 2026-08-21 06:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '8a2f4b6c9d1e'
down_revision: Union[str, None] = '7a2e5f8b3c4d'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ① 回填 NULL 来源为 manual（0004 已回填联动/自动，此处兜底其余 NULL 行）
    op.execute("UPDATE supply_demand_matches SET source = 'manual' WHERE source IS NULL")

    # ② source 归一：先丢旧 CHECK（允许 NULL），再置 NOT NULL + 服务端默认，最后建严格 CHECK
    op.drop_constraint('supply_demand_matches_source_chk', 'supply_demand_matches', type_='check')
    op.alter_column(
        'supply_demand_matches', 'source',
        existing_type=sa.String(length=20),
        nullable=False,
        server_default='manual',
    )
    op.create_check_constraint(
        'supply_demand_matches_source_chk', 'supply_demand_matches',
        "source IN ('auto_ship','auto_match','manual')",
    )

    # ③ 丢弃列前先把 matched_qty 收敛到「双列最小值」不变量：修复存量 0.0001 量纲漂移，
    #    确保丢弃后由双列派生的 matched_qty 与丢弃前一致（无损）。仅处理双列均非空的行；
    #    双列有 NULL 的明细级行（理论上不存在）保持原样，丢弃后由派生逻辑统一处理。
    op.execute(
        "UPDATE supply_demand_matches "
        "SET matched_qty = LEAST(supply_qty, purchase_qty) "
        "WHERE supply_qty IS NOT NULL AND purchase_qty IS NOT NULL "
        "AND matched_qty IS DISTINCT FROM LEAST(supply_qty, purchase_qty)"
    )
    # 删除 legacy 兼容列 matched_qty（双列 supply_qty / purchase_qty 已完整承载）
    op.drop_column('supply_demand_matches', 'matched_qty')

    # ④ 新增 (供货下单项, 批次) 复合索引，服务「未匹配量按批次去重扣减」查询。
    #    注意：batch_id 列本身带 index=True（自动索引 ix_supply_demand_matches_batch_id），
    #    服务于「仅按批次查询」的场景，与复合索引互补，二者均保留，不在本迁移中丢弃。
    op.create_index(
        'ix_matches_shipment_batch', 'supply_demand_matches',
        ['supply_shipment_id', 'batch_id'],
    )

    # ⑤ 看板查询加速：部分索引
    op.create_index(
        'ix_shipments_kind_order', 'supply_shipments',
        ['kind', 'contract_id'], postgresql_where="kind = 'order'",
    )
    op.create_index(
        'ix_po_contract_no_null', 'purchase_orders',
        ['contract_id'], postgresql_where="supply_contract_no IS NULL",
    )


def downgrade() -> None:
    # ⑤ 丢弃部分索引
    op.drop_index('ix_po_contract_no_null', table_name='purchase_orders')
    op.drop_index('ix_shipments_kind_order', table_name='supply_shipments')

    # ④ 仅丢弃本迁移新增的复合索引；batch_id 单列索引由模型 index=True 维持，不在本迁移管理。
    op.drop_index('ix_matches_shipment_batch', table_name='supply_demand_matches')

    # ③ 加回 matched_qty 兼容列（数据无法还原，留 NULL）
    op.add_column(
        'supply_demand_matches',
        sa.Column('matched_qty', sa.Numeric(14, 4), nullable=True),
    )

    # ② source 还原为可空 + 旧 CHECK
    op.alter_column(
        'supply_demand_matches', 'source',
        existing_type=sa.String(length=20),
        nullable=True,
        server_default=None,
    )
    op.drop_constraint('supply_demand_matches_source_chk', 'supply_demand_matches', type_='check')
    op.create_check_constraint(
        'supply_demand_matches_source_chk', 'supply_demand_matches',
        "source IS NULL OR source IN ('auto_ship','auto_match','manual')",
    )
