"""0080 供货下单新增「预计到货日期」列（supply_shipments.expected_date）

背景
----
供货合同「下单」弹窗一直有「预计到货日期」输入框，但该值此前**没有落库位置**：
``SupplyShipmentCreate.expected_date`` 只是**联动采购下单**的载荷 —— 只有用户在弹窗里
选了「对应采购合同」时才随 ``purchase_item_id`` 一起提交，被写进联动生成的
``PurchaseOrder.expected_date``；没选采购合同时该值被前端丢弃。

由此产生两个问题：

1. **填了却看不见**：供货侧手工下单（无采购联动）填的预计到货日期直接丢失，
   供货合同「下单」列表也无法展示（用户看不到自己填过什么）；
2. **两侧口径分裂**：采购合同「下单」弹窗此前连输入框都没有，而 ``PurchaseOrder.expected_date``
   列自 0001 起就存在、``PurchaseOrderRead`` 也一直回传，纯属前端漏接。

本迁移做什么
-----------
``supply_shipments`` 增 ``expected_date DATE NULL`` —— 供货下单自身的预计到货日期。

设计要点
-------
- **可空、无 server_default**：到货记录（``kind='arrive'``）没有预计到货语义，恒为 NULL；
  手工存量数据同样 NULL。刻意不给默认值，避免把「没填」渲染成某个具体日期。
- 联动下单时两侧**同源同值**：``create_shipment`` 写①把值落供货单，
  写③再原值写入 ``PurchaseOrder.expected_date``，保证两边永不漂移。
- 无索引：按预计到货日期检索/排序不是已知访问模式，加索引是零收益的写放大。

幂等性
-----
``ADD COLUMN IF NOT EXISTS``（PG 原生支持，重复执行是 no-op），故本迁移整体幂等。

与 `init_db` 的双真源
--------------------
生产 entrypoint = 先 alembic 再 init_db 取并集；本迁移对应
``app/database.py::init_db`` 侧同步补一条 ``ADD COLUMN IF NOT EXISTS``
（存量库只跑过 create_all 时兜底，否则 INSERT 会 UndefinedColumnError）。
一致性由 ``tests/api/test_alembic_migration.py``（对象差分）钉住。
"""
from typing import Union

from alembic import op

revision: str = "b9d1e2f3a4b5"
down_revision: Union[str, None] = "a1b2c3d4e5fc"  # 0079 item.remark 并入 expected
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None


def upgrade() -> None:
    # 裸 DDL + IF NOT EXISTS：op.add_column 无幂等能力，重复执行会报错。
    op.execute("ALTER TABLE supply_shipments ADD COLUMN IF NOT EXISTS expected_date DATE")


def downgrade() -> None:
    op.execute("ALTER TABLE supply_shipments DROP COLUMN IF EXISTS expected_date")
