"""0083 明细调整审计扩展税率维度（supply/purchase_qty_adjustments）

背景
----
合同明细的「调整数量」弹窗 2026-10-17 扩建为「调整」弹窗：两行提交，第一行数量、
第二行税率，保存时一次调整可只改数量、只改税率、或两者同改。此前
``*_qty_adjustments`` 只有 ``old_qty/new_qty`` 两列且 NOT NULL，税率调整**无处留痕**
—— 与「税率的调整也要进入审计」的需求直接冲突。

本迁移做什么
-----------
两侧调整表各加两列、松两列：

- ``ADD COLUMN IF NOT EXISTS old_tax_rate NUMERIC(6,4)`` / ``new_tax_rate``（可空）；
- ``ALTER COLUMN old_qty DROP NOT NULL`` / ``new_qty``（可空）。

设计要点
-------
- **四列均可空、按 ``is not None`` 判别维度**：一行审计 = 一次调整操作，含数量变更、
  税率变更或两者；未涉及的维度留 NULL。读取侧（list 端点 / 前端日志 / 审计页两个
  页签）必须按 NULL 判别，**勿把 NULL 当 0 渲染**。
- **存量历史行不受影响**：老行 tax 两列为 NULL、qty 两列原值保留，语义即「纯数量调整」。
- **表名/模型名不变**：``supply_qty_adjustments`` 等仍是明细调整审计的唯一真源，
  避免改名牵连 print/audit/e2e 一片；用户侧口径由「数量调整日志 → 数量/税率调整日志」
  的页签更名承载。

幂等性
-----
``ADD COLUMN IF NOT EXISTS`` 为 PG 原生幂等；``ALTER COLUMN ... DROP NOT NULL`` 对
已可空的列重复执行是 no-op（NOTICE 非 ERROR）。故本迁移整体可重复执行。

与 `init_db` 的双真源
--------------------
生产 entrypoint = 先 alembic 再 init_db 取并集；本迁移对应
``app/database.py::init_db`` 侧同步补同样的 ADD/DROP NOT NULL（存量库只跑过
create_all 时兜底，否则 INSERT 会 UndefinedColumnError）。
一致性由 ``tests/api/test_alembic_migration.py``（对象差分）钉住。
"""
from typing import Union

from alembic import op

revision: str = "e6f7a8b9c0d1"  # 0083
down_revision: Union[str, None] = "d5f6a7b8c9d0"  # 0082 purchase_orders.expected_date_edited_at
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

_TABLES = ("supply_qty_adjustments", "purchase_qty_adjustments")


def upgrade() -> None:
    # IF NOT EXISTS / DROP NOT NULL 均幂等（与 0080/0082 同手法，勿改 op.add_column）。
    for _tbl in _TABLES:
        op.execute(f"ALTER TABLE {_tbl} ADD COLUMN IF NOT EXISTS old_tax_rate NUMERIC(6,4)")
        op.execute(f"ALTER TABLE {_tbl} ADD COLUMN IF NOT EXISTS new_tax_rate NUMERIC(6,4)")
        op.execute(f"ALTER TABLE {_tbl} ALTER COLUMN old_qty DROP NOT NULL")
        op.execute(f"ALTER TABLE {_tbl} ALTER COLUMN new_qty DROP NOT NULL")


def downgrade() -> None:
    # 逆向先收 NOT NULL 会因存量 NULL 行失败 ⇒ 仅删税率列，qty 可空性保留
    #（回滚到「仅数量」旧形态由后续迁移或人工处理，此处不做有损操作）。
    for _tbl in _TABLES:
        op.execute(f"ALTER TABLE {_tbl} DROP COLUMN IF EXISTS new_tax_rate")
        op.execute(f"ALTER TABLE {_tbl} DROP COLUMN IF EXISTS old_tax_rate")
