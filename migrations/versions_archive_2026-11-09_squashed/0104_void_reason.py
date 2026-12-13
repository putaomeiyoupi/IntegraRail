"""0104 单据作废补 `void_reason` / `voided_by`（R-0247 作废簿「谁 / 原因」）

背景
----
方案 P2-6 对「作废簿」的原始要求是四项：**哪些号被作废、原因、谁、何时**。
R-0243（作废簿端点）与 0103（`number_allocations.voided_at`）只落了「哪些号 / 何时」，
「谁 / 原因」两项目前**无处可查**：

- `number_allocations` 在 `audit.EXCLUDED_TABLES` 里（自身即占用真源）⇒ 没有 `change_log` 兜底，
  查不到是谁改的状态；
- 8 张单据表虽然有 `trg_audit_change`（能反查操作人与前后值），但那是 JSONB 快照，
  要回答「这张单为什么作废」得人去读 before/after 找原因 —— 而**原因本身当时根本没记录**。

⇒ 在 8 张可作废单据表上各补两列：
  `void_reason VARCHAR(200)`  作废原因（人工填写，必填在接口层校验）
  `voided_by   INTEGER`       作废操作人（用户 id，不建 FK，与 `created_by` 同口径）

为什么不建外键：`users` 行可能被停用/改名，作废这条业务事实不该因用户表变动而受限；
且全项目 `created_by` 列均不建 FK（除 `contract.py` 两处历史写法），保持一致。

⚠️ **不补 `number_allocations`**：那是「号」的占用真源，不是「单据」的业务记录。
   作废簿按 `template_key`（AR/PO/SO/SA/TR/RC/PY）反查对应单据表取这两列，
   套打批次号（PB-）只登记不挂业务行，故该两列对它恒为 NULL —— 这是设计，不是遗漏。

幂等：`ADD COLUMN IF NOT EXISTS`，与 `init_db` 的补列清单双真源（`database.py`）。
不改 0097 / 0103 的任何字节。
"""
from typing import Sequence, Union

from alembic import op

revision: str = "d7a2b5e8f143"  # 0104
down_revision: Union[str, None] = "c4f1a8d2e639"  # 0103 na_voided_at
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# 8 张可作废单据表（与 doc_void / 方案 §13.2 同一份清单）
VOIDABLE_TABLES = (
    "supply_shipments",
    "transfer_records",
    "purchase_arrivals",
    "purchase_orders",
    "supply_collections",
    "purchase_payments",
    "pricing_applies",
    "purchase_pricing_applies",
)


def upgrade() -> None:
    for tbl in VOIDABLE_TABLES:
        op.execute(
            f"ALTER TABLE {tbl} "
            f"ADD COLUMN IF NOT EXISTS void_reason VARCHAR(200)"
        )
        op.execute(
            f"ALTER TABLE {tbl} "
            f"ADD COLUMN IF NOT EXISTS voided_by INTEGER"
        )


def downgrade() -> None:
    for tbl in VOIDABLE_TABLES:
        op.execute(f"ALTER TABLE {tbl} DROP COLUMN IF EXISTS voided_by")
        op.execute(f"ALTER TABLE {tbl} DROP COLUMN IF EXISTS void_reason")
