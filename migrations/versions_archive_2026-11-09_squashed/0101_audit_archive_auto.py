"""0101 审计归档：自动定时归档设置（P4a-5 / `R-0240` 追加）

用户 2026-10-30 追加：A（监控）/ B（缩小审计面）不做；**是否自动定时归档做成 UI 设置项**。

内容（只加列，不动表结构语义）：
  · `audit_archive_config.auto_enabled`（默认 false）—— 是否每天自动归档
  · `audit_archive_config.auto_hour`（默认 3，CHECK 0–23）—— 每天几点（服务器本地时区）
  · `audit_archive_config.last_auto_at` —— 今天是否已自动跑过（**手动执行不影响它**）
  · `audit_archive_runs.auto` —— 该批次是自动还是手动触发（台账可分辨）

⚠️ 与 `init_db` 双真源：新列进 `init_db` 补列清单，否则「只跑过 create_all 的历史库」缺列。
⚠️ 自动归档**不改变不可逆语义**：它只是"到点搬"，不提供关闭分库的能力。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "d8f2b5c0e473"  # 0101
down_revision: Union[str, None] = "c7e1a4b9d362"  # 0100 audit_archive
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("ALTER TABLE audit_archive_config ADD COLUMN IF NOT EXISTS auto_enabled BOOLEAN NOT NULL DEFAULT false")
    op.execute("ALTER TABLE audit_archive_config ADD COLUMN IF NOT EXISTS auto_hour INTEGER NOT NULL DEFAULT 3")
    op.execute("ALTER TABLE audit_archive_config ADD COLUMN IF NOT EXISTS last_auto_at TIMESTAMP WITH TIME ZONE")
    op.execute(
        "ALTER TABLE audit_archive_config ADD CONSTRAINT ck_audit_archive_auto_hour "
        "CHECK (auto_hour BETWEEN 0 AND 23)"
    )
    op.execute("ALTER TABLE audit_archive_runs ADD COLUMN IF NOT EXISTS auto BOOLEAN NOT NULL DEFAULT false")


def downgrade() -> None:
    op.execute("ALTER TABLE audit_archive_config DROP CONSTRAINT IF EXISTS ck_audit_archive_auto_hour")
    for col in ("last_auto_at", "auto_hour", "auto_enabled"):
        op.execute(f"ALTER TABLE audit_archive_config DROP COLUMN IF EXISTS {col}")
    op.execute("ALTER TABLE audit_archive_runs DROP COLUMN IF EXISTS auto")
