"""0103 编号登记表补 `voided_at`（R-0243 作废簿）

背景
----
`number_allocations` 的状态机是 `live → recycled`（删除回收，有 `recycled_at`）与
`live → voided`（单据作废，永久占位）。0097 建表时**只给了 `recycled_at`**，
`voided` 这条边没有对应时间列 —— 于是「作废簿」查得到号、查不到**什么时候作废的**。

R-0243 的收口条件明确要求作废簿返回「号 / scope / **作废时间** / doc_id」⇒ 补这一列。
⚠️ 该表在 `audit.EXCLUDED_TABLES` 里（编号登记表本身就是占用真源，不重复记审计）⇒
   作废时间无法从 `change_log` 反查，只能靠本列。

幂等：`ADD COLUMN IF NOT EXISTS`，与 `init_db` 的补列清单双真源（`database.py`）。
不改 0097 的任何字节。
"""
from typing import Sequence, Union

from alembic import op

revision: str = "c4f1a8d2e639"  # 0103
down_revision: Union[str, None] = "f2c9d7a6b153"  # 0102 audit_archive_conn
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE number_allocations "
        "ADD COLUMN IF NOT EXISTS voided_at TIMESTAMP WITH TIME ZONE"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE number_allocations DROP COLUMN IF EXISTS voided_at")
