"""0081 预计到货日期不得早于下单日期（DB 层第 3 道防线）

背景
----
「预计到货日期 ≥ 下单日期」此前只有**前端**一道校验
（``frontend/js/common.js`` 的 ``fieldRule('date')`` + ``checkDateField`` 的
``notBeforeField``）。前端校验只是 UI 层的即时提示，任何绕过它的路径都能写进
``expected_date < order_date`` 的脏数据：直接调 API、脚本、Excel 导入、
将来的定时任务。2026-10-16 起把这条规则按**三层防线**落地
（规范见 ``docs/validation_cross_end_convention.md``）：

1. 前端 ``fieldRule`` + ``notBeforeField``（已有，本次不动）
2. 后端 ``app/number_checks.expected_date_guard``（本次同批新增，可读的 400）
3. **DB CHECK 约束**（本迁移）—— 连脚本也绕不过

为什么选 CHECK 而不是触发器/结构改造
------------------------------------
- 触发器要改「写入口」，而写入口将来可能变多（API、导入、脚本、任务）；
  CHECK 是**所有写路径的公共闸门**，加一次就够。
- 「预计到货天数（整数）」那种结构化建模能彻底消灭两个可比日期，但要迁移历史
  数据、改导出/打印口径，代价远超本条规则的价值 —— 明确不做。
- 日期关系是**同行两列的确定关系**（不查表、不看运行时状态），
  正适合下沉为 CHECK；跨表关系（如到货不得早于下单的联动采购单）则**不适合**。

涉及两张表
----------
- ``supply_shipments``：``expected_date >= shipment_date``（供货下单）
- ``purchase_orders``：``expected_date >= order_date``（采购下单；含联动生成的）

⚠️ 存量数据体检
--------------
约束一旦加上，**已有的违规行会让这两张表的任何 INSERT/UPDATE 直接失败**。
因此本迁移**先体检再落约束**：体检非空则跳过该表并 ``raise``，
让部署方先清洗存量数据，而不是等到线上写入报错才发现。
清洗口径：对每条违规行，把 ``expected_date`` 置 NULL（「没填」语义安全），
或按业务确认修正为不早于下单日期的值。

幂等性
------
``DROP CONSTRAINT IF EXISTS`` + ``ADD CONSTRAINT`` 无条件重建：
内容正确时被删除后原样重建（net no-op），内容过时（未来若有迁移改动本约束）
时被自动修正 —— 与 ``app/database.py`` 里 ``ck_ucp_code_prefix`` 的做法一致。

与 ``init_db`` 的双真源
--------------------
``app/database.py::init_db`` 侧同步同样的体检 + 幂等重建，
一致性由 ``tests/api/test_alembic_migration.py``（12 类对象差分）钉住。
"""
from typing import Union

from alembic import op

revision: str = "c4e5f6a7b8c9"
down_revision: Union[str, None] = "b9d1e2f3a4b5"  # 0080 supply_shipments.expected_date
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None


# (表, 预计到货列, 下单列, 约束名)
_TARGETS = (
    ("supply_shipments", "expected_date", "shipment_date",
     "ck_supply_shipments_expected_ge_shipment"),
    ("purchase_orders", "expected_date", "order_date",
     "ck_purchase_orders_expected_ge_order"),
)


def upgrade() -> None:
    import sqlalchemy as sa

    conn = op.get_bind()
    dirty = []
    for tbl, own, base, ckname in _TARGETS:
        n = conn.execute(sa.text(
            f"SELECT count(*) FROM {tbl} WHERE {own} IS NOT NULL AND {base} IS NOT NULL AND {own} < {base}"
        )).scalar_one()
        if n:
            # 不静默跳过：约束缺失等于第 3 层防线失效，必须让部署方看见。
            dirty.append(f"{tbl}: {n} 行 {own} < {base}")
            continue
        conn.execute(sa.text(f"ALTER TABLE {tbl} DROP CONSTRAINT IF EXISTS {ckname}"))
        conn.execute(sa.text(
            f"ALTER TABLE {tbl} ADD CONSTRAINT {ckname} CHECK ({own} IS NULL OR {own} >= {base})"
        ))
    if dirty:
        raise RuntimeError(
            "0081 拒绝落约束：存在存量违规数据（预计到货日期早于下单日期）。"
            "请先清洗后再重跑本迁移 —— " + "; ".join(dirty)
        )


def downgrade() -> None:
    for _tbl, _own, _base, ckname in _TARGETS:
        op.execute(f"ALTER TABLE {_tbl} DROP CONSTRAINT IF EXISTS {ckname}")
