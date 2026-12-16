"""到货库存数量快照「去沉默零值」：去 server_default、加正数 CHECK。

背景（`R-0305` 收尾）：`purchase_arrivals.stock_qty` 是库存口径的唯一真源。
0024 建列时给了 `server_default='0'` + Python 端「拷贝 qty」的默认值，于是：
  - 任何漏写该列的路径（裸 SQL / 新端点）会静默落 **0**；
  - `warehouse_service` 再用 `stock_qty or arrival.qty` 兜底 ⇒ 0 被当成 1:1，
    账实差一个数量级也没有任何信号。
0025 把这两层兜底去掉：写入口必须显式给值，DB 侧用 CHECK 顶住。

存量已核对（2026-12-13 开发库）：`stock_qty <= 0` 的行数为 0，故约束可安全添加。
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0025_arrival_stock_qty_strict"
down_revision: Union[str, None] = "0024_unit_conversion"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_CK = "ck_purchase_arrivals_stock_qty_positive"


def upgrade() -> None:
    op.alter_column("purchase_arrivals", "stock_qty", server_default=None)
    op.create_check_constraint(_CK, "purchase_arrivals", "stock_qty > 0")


def downgrade() -> None:
    op.drop_constraint(_CK, "purchase_arrivals", type_="check")
    op.alter_column("purchase_arrivals", "stock_qty", server_default="0")
