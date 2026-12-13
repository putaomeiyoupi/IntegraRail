"""0098 金额变动事件账（P4′ / R-0235，DEC-1=D 金额侧）

设计见 `docs/DELETE_LEDGER_PLAN_2026-10-29.md` §10.1 DEC-1=D 与 `app/amount_events.py`。

内容（四块）：
  ① 建表 `amount_events`（side/item_id/delta/txid/at/op；与 models.finance.AmountEvent
     逐字一致 —— 对象差分守卫抓漂移；PK 名走默认 `<表名>_pkey` 房规）。
  ② 差分触发器：`AFTER INSERT OR UPDATE OF <金额列>`，NEW−OLD 非 0 才记
     （SQL 真源 = app.amount_events.event_trigger_sqls）。**DB 层是关键**：
     既有金额回写全部是裸 SQL UPDATE（supply.py ×2 / purchase.py ×2），
     应用层钩子盖不住，触发器同一事务内直接可见。
  ③ 期初回填：金额非 0 且无任何事件的存量行各记一条 backfill（delta=列值，
     txid=NULL；幂等 NOT EXISTS 判重），使 telescoping 恒等式对全部历史行成立。
  ④ 表注释（复用 comment_sqls 全量幂等执行；amount_events 条目已入 TABLE_COMMENTS）。

⚠️ telescoping 恒等式（backfill+ΣΔ==列）只能证明「不漏记」，不能证明「列对」——
   错误的写路径会被如实记账。禁止当金额正确性校验用（方案 §10.4 / 收口条件④）。

与 `init_db` 双真源：init_db 侧 create_all 按模型建表（本表是新表，无需补列清单），
触发器 + 回填复用本迁移同一函数，每次启动幂等重跑。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.amount_events import backfill_sqls, event_trigger_sqls
from app.delete_guards import comment_sqls

revision: str = "a4c9e1d7f258"  # 0098
down_revision: Union[str, None] = "e8b2f6a4c1d9"  # 0097 delete_semantics
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ① 建表（列型与 models.finance.AmountEvent 逐字一致；无 FK —— item_id 多态指向
    #    supply_items / purchase_items，按 side 区分）
    op.create_table(
        "amount_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("side", sa.String(10), nullable=False),
        sa.Column("item_id", sa.Integer(), nullable=False),
        sa.Column("delta", sa.NUMERIC(14, 4), nullable=False),
        sa.Column("txid", sa.BigInteger(), nullable=True),
        sa.Column("at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("op", sa.String(40), nullable=False),
        sa.Index("ix_amount_events_side_item_id", "side", "item_id"),
    )
    # ② 差分触发器（先挂触发器、后回填：回填只 INSERT 进 amount_events，不自触发）
    for sql in event_trigger_sqls():
        op.execute(sql)
    # ③ 期初回填（幂等：金额非 0 且无任何事件的存量行才补）
    for sql in backfill_sqls():
        op.execute(sql)
    # ④ 表注释（comment_sqls 全量幂等；amount_events 条目在 TABLE_COMMENTS）
    for sql in comment_sqls():
        op.execute(sql)


def downgrade() -> None:
    # 触发器 + 函数随表一起退场（本表无下游读者，downgrade 即弃用整条链路）
    for tbl in ("supply_items", "purchase_items"):
        op.execute(f"DROP TRIGGER IF EXISTS trg_amount_event_log ON {tbl}")
    op.execute("DROP FUNCTION IF EXISTS ssr_amount_event_log()")
    op.drop_table("amount_events")
