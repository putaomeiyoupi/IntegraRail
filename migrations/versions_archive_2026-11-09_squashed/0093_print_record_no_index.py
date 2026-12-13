"""0093 打印日志按单号索引（P0 / R-0228）

背景
----
删除前的「是否已打印」守卫（`app/print_guard.py`）要按**单号**反查打印记录，且必须查两张表：

- `print_logs.record_no` —— 单条打印（合并套打时该列为 NULL）；
- `print_batch_records.record_no` —— 合并套打的逐条单号。

打印日志是 append-only、随使用量增长的表；没有索引时每次删除都会全表扫。本迁移补两个索引，
与模型的 `index=True` 同名（`ix_<table>_record_no`），保证 alembic 与 create_all 两侧一致。

幂等：`IF NOT EXISTS` / `IF EXISTS`。
"""
from typing import Sequence, Union

from alembic import op

revision: str = "d9a3f5c71b62"  # 0093
down_revision: Union[str, None] = "c4e08b7d1f35"  # 0092 rate_limit_windows
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("CREATE INDEX IF NOT EXISTS ix_print_logs_record_no ON print_logs (record_no)")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_print_batch_records_record_no "
        "ON print_batch_records (record_no)"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_print_batch_records_record_no")
    op.execute("DROP INDEX IF EXISTS ix_print_logs_record_no")
