"""供需匹配：采购下单/采购明细唯一（v4 §4.1 / §5 第 3 条）

规则
----
1 供货 → N 采购；**反向禁止** —— 一条采购下单 / 采购明细只能属于**一条**供货。
匹配后即使还有剩余量，也不能再匹配给别的供货（剩余量算库存）。

落地方式
--------
服务端守卫（`app/routers/matching.py::_assert_purchase_free`）+ 两条**部分唯一索引**
（NULL 不参与比较：明细级匹配的 `purchase_order_id` 为空，不能被唯一索引互相挡）。

先检查重复再建索引：存量若有重复（旧规则允许 N:1），直接报错并列出冲突键，
不做自动归并 —— 归并要决定「保留哪条供货」，是业务决策，迁移不该猜。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a7c1d4e9b216"
down_revision: Union[str, None] = "c3d8a1f52e47"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _assert_no_duplicates(conn) -> None:
    for col in ("purchase_order_id", "purchase_item_id"):
        dups = conn.execute(sa.text(
            f"SELECT {col} AS k, count(*) AS n FROM supply_demand_matches "
            f"WHERE {col} IS NOT NULL GROUP BY {col} HAVING count(*) > 1 ORDER BY 1"
        )).all()
        if dups:
            detail = ", ".join(f"{row.k}×{row.n}" for row in dups[:20])
            raise RuntimeError(
                f"supply_demand_matches.{col} 存在重复（{detail}）："
                f"v4 只允许「1 供货 → N 采购」，请先人工决定保留哪条匹配并删除其余，再升级"
            )


def upgrade() -> None:
    conn = op.get_bind()
    _assert_no_duplicates(conn)
    op.execute(sa.text(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_sdm_purchase_order "
        "ON supply_demand_matches (purchase_order_id) "
        "WHERE purchase_order_id IS NOT NULL"
    ))
    op.execute(sa.text(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_sdm_purchase_item "
        "ON supply_demand_matches (purchase_item_id) "
        "WHERE purchase_item_id IS NOT NULL"
    ))


def downgrade() -> None:
    op.execute(sa.text("DROP INDEX IF EXISTS uq_sdm_purchase_item"))
    op.execute(sa.text("DROP INDEX IF EXISTS uq_sdm_purchase_order"))
