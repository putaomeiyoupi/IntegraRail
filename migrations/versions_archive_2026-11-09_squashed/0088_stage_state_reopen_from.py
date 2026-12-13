"""0088 阶段结论表加 reopen_from（复测窗口基线时间）

背景
----
2026-10-20 使用者定调：**允许每一轮只调部分调试项（含首轮）**，阶段完成判据由
「某一轮全项通过」改为「**跨轮累积**」—— 该阶段每个项在基线之后都**被调试过**
（覆盖面，防漏），且每个项的**最新一次结果为「通过」**（结论，不拿旧记录洗白）。

这条规则需要「基线」概念：重开一个阶段后，之前的历史记录**不该再参与**完成判定，
否则重开毫无意义（历史里已经全过 ⇒ 重开瞬间又满足完成条件）。而
``commissioning_device_stage_states`` 原本只有 ``status`` / ``remark``，**无处记基线**。

本迁移做什么
-----------
``ADD COLUMN IF NOT EXISTS reopen_from TIMESTAMPTZ NULL``

设计要点
-------
- **可空，NULL = 从未重开** ⇒ 判定时「统计全部历史记录」。
  ⚠️ 这也是**存量数据**的语义：存量阶段状态行的 ``reopen_from`` 为 NULL，
  其完成判定继续按全历史算 ⇒ 存量设备的阶段状态**不会因为本次口径变更而突变**。
- 时间戳用 ``TIMESTAMPTZ``（与表内 ``created_at`` / ``updated_at`` 同型），
  比较侧统一走 ``performed_at >= reopen_from``。
- ⚠️ 比较口径必须是「**记录的** ``performed_at``」而不是「记录的 id」——
  记录可被更正（``submitRecordEdit`` 走整体替换），id 序与时间序未必一致。

与 ``init_db`` 的双真源
----------------------
生产 entrypoint = 先 alembic 再 ``init_db`` 取并集；本迁移对应
``app/database.py::init_db`` 侧同步补同样的 ADD COLUMN（存量库只跑过
``create_all`` 时兜底，否则 INSERT 会 UndefinedColumnError）。
一致性由 ``tests/api/test_alembic_migration.py``（对象差分）钉住。

幂等性
-----
``ADD COLUMN IF NOT EXISTS`` 为 PG 原生幂等 ⇒ 可重复执行。
"""
from typing import Union

from alembic import op

revision: str = "cda274657b22"  # 0088
down_revision: Union[str, None] = "59ac9ce6f15e"  # 0087 pricing_deductions
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

_TABLE = "commissioning_device_stage_states"


def upgrade() -> None:
    # IF NOT EXISTS 幂等（与 0080/0082/0083 同手法，勿改成 op.add_column）。
    op.execute(
        f"ALTER TABLE {_TABLE} ADD COLUMN IF NOT EXISTS reopen_from TIMESTAMPTZ NULL"
    )


def downgrade() -> None:
    # DROP COLUMN IF EXISTS 幂等；⚠️ 降级会**丢失复测窗口基线**，
    # 旧代码没有「只统计基线之后」的概念 ⇒ 降级后判定结果会变化，属预期。
    op.execute(f"ALTER TABLE {_TABLE} DROP COLUMN IF EXISTS reopen_from")
