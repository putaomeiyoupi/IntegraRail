"""0082 联动采购下单「预计到货日期已被单独调整」标记列

背景（方案 D，2026-10-16）
--------------------------
一次联动下单会产出**两张单、两组日期**：供货下单（``supply_shipments``）与联动生成的
采购下单（``purchase_orders``）。创建时二者同源同值
（``app/routers/supply.py::create_shipment`` 里 ``order_date=payload.shipment_date``、
``expected_date=payload.expected_date``），所以采购单的 ``expected_date`` 起初是供货单的
**派生值**，不是独立值。

真正的分叉点是**采购侧被单独编辑**：那一刻起采购单才成为独立单据。语义定为：

  - 采购侧从未单独编辑 ⇒ 供货单改日期时**同步**过去（派生值仍成立）；
  - 采购侧已单独编辑   ⇒ 不再同步（尊重采购侧独立值），但受
    ``number_checks.linked_expected_date_guard`` 的上界收敛
    （采购到货不得晚于供货到货，且不早于自己的下单日期）。

要让第 1 条可判定，必须能区分「这个值还是派生的」与「这个值被人改过」。这就是本列的
唯一职责 —— **不做关系，不存值，只记「有没有被单独改过」**。

为什么不能靠「比较两侧日期是否相等」来判断
------------------------------------------
相等 ⇒ 可能是从未改过，也可能是改完又被改回原值。两种情况对「是否同步」的答案相反，
所以必须显式记账。

⚠️ 存量数据一律置 NULL（= 从未单独编辑）
-----------------------------------------
本列上线前，系统里**不存在**采购下单的编辑入口（``purchase_orders`` 此前只有 create /
delete），因此所有存量行在语义上都必然是「从未单独编辑」。把它们置 NULL 是事实陈述，
不是猜测，不存在需要人工判断的存量歧义。

与 ``init_db`` 的双真源
---------------------
``app/database.py::init_db`` 侧同步同样的 ``ADD COLUMN IF NOT EXISTS`` 兜底，
一致性由 ``tests/api/test_alembic_migration.py``（12 类对象差分）钉住。
"""
from typing import Union

from alembic import op

revision: str = "d5f6a7b8c9d0"  # 0082
down_revision: Union[str, None] = "c4e5f6a7b8c9"  # 0081 expected_date CHECK
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

_TABLE = "purchase_orders"
_COLUMN = "expected_date_edited_at"


def upgrade() -> None:
    # IF NOT EXISTS 而非 op.add_column：后者无幂等能力，重复执行会报
    # DuplicateColumn。与 0080 给 supply_shipments.expected_date 的做法一致。
    op.execute(f"ALTER TABLE {_TABLE} ADD COLUMN IF NOT EXISTS {_COLUMN} TIMESTAMPTZ")


def downgrade() -> None:
    op.execute(f"ALTER TABLE {_TABLE} DROP COLUMN IF EXISTS {_COLUMN}")
