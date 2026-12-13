"""0099 金额事件账 append-only 守卫（R-0235 复查）

设计见 `app/amount_events.py::append_only_sqls`。

内容（两块，均幂等）：
  ① 守卫函数 `ssr_amount_events_append_only()` —— BEFORE UPDATE OR DELETE：
     默认 `RAISE EXCEPTION` 拒绝改/删；仅当同事务/会话显式
     `set_config('app.amount_event_purge','on', …)` 时放行（测试共享库还原器
     与运维事务级排障的唯一通道）。
  ② 触发器 `trg_amount_events_append_only`（FOR EACH ROW）。

为什么必须**DB 层强制**：telescoping 恒等式（backfill+ΣΔ==列）的全部证明力都建立在
「事件行不可篡改」上 —— 能改事件就能掩盖对金额列的改动，恒等式照样成立；而
`amount_events` 已列入审计排除表（EXCLUDED_TABLES），改它**零痕迹**。

⚠️ 本迁移刻意**不修改 0098**（已收口）：0098 在全新库上不建该守卫，由本迁移补；
   两条路径（alembic 链 / init_db）最终对象一致，由 test_alembic_migration 的对象差分守。
⚠️ seed `--reset` 用 TRUNCATE，**不触发行级 BEFORE 触发器** ⇒ 不需要豁免，
   也不会被本守卫拦（TRUNCATE 清 `_RESET_TABLES` 时 amount_events 在清单内）。
"""
from typing import Sequence, Union

from alembic import op

from app.amount_events import append_only_sqls

revision: str = "b5d0f2a8c361"  # 0099
down_revision: Union[str, None] = "a4c9e1d7f258"  # 0098 amount_events
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    for sql in append_only_sqls():
        op.execute(sql)


def downgrade() -> None:
    # 只回滚守卫（事件账本体与差分触发器留在原处：它们属 0098 的范围）
    op.execute("DROP TRIGGER IF EXISTS trg_amount_events_append_only ON amount_events")
    op.execute("DROP FUNCTION IF EXISTS ssr_amount_events_append_only()")
