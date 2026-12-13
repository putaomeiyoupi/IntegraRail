"""0048 供货明细分类扩容：supply_items 补 cate5 / cate6（容量 4 → 6）

背景（2026-09-12「浮动层级」改造）
----------------------------------
分类层级数原本是**硬编码 4**：物理列 cate1~cate4、``categories.py`` 的 ``parent.level >= 4``
门禁、导入别名表、判重键、导出表头、前端 4 个死 select……同一语义散落在 22 处。
本批把层级数收敛为**单一真源** ``app/cate_levels.py::MAX_CATE_LEVEL``（= 6），其余一律派生。

为什么是 6（实测依据，dev 库 2026-09-12）
-----------------------------------------
    categories 树 max(level)          : 4    （16 节点：1级4 / 2级6 / 3级5 / 4级仅1）
    supply_items 12 行实际用到的深度  : 3级 = 9 行、4级 = 1、2级 = 1、未分类 = 1
    独立旁证                          : 某工程源表近千行，chain 最长 4 层

⇒ 现实极值 4 级，且现行 4 级上限**从未被顶住过**（全库仅 1 行用到第 4 级）
⇒ ``6 = 现实极值 + 2 层余量``。刻意不取 8/10：成本差≈0，但会多出几乎恒 NULL 的列与
   Excel 模板列（认知成本），换的是 0 概率的收益。

本迁移做什么
------------
只加两列（``VARCHAR(80) NULL``）——**纯增量、无数据改写、可回滚**。

- 「浮动层级」的体验来自**前端按分类树实际深度动态渲染**（树只有 2 级就只给 2 个下拉），
  与列数无关：列数是**容量**，不是**表现**。
- 加列**不改变任何历史数据的判重结果**：``_cate_key`` 尾部全为 ``None``，
  ``(mid, cate1..cate4, None, None)`` 与扩容前的 4 元组**语义逐字等价**。
  该不变量由 ``tests/api/test_supply_cate_level.py`` 钉住。

幂等性
------
PG 原生 ``ADD COLUMN IF NOT EXISTS`` 天然幂等（第二次起发 NOTICE skipping，非 ERROR）。
与 ``app/database.py::init_db`` 的同名 ADD **双真源一致**：生产 entrypoint = 先 alembic
再 init_db 取并集；init_db 兜底「只跑过 create_all、未走迁移链」的存量库 ——
``create_all`` **不会**给已存在的表补列，缺这两列会让明细 INSERT 直接 ``UndefinedColumnError``。

⚠️ 刻意**不** import ``app.cate_levels``
----------------------------------------
迁移行为必须**冻结在写下它的那一刻**：日后把 ``MAX_CATE_LEVEL`` 调到 8，不能让本迁移跟着
变成「加 4 列」—— 那会与将来的 0049 重复且结果不可预期。故此处**显式列出**本次要加的两列。
"""
from typing import Union

from alembic import op

revision: str = "b1c2d3e4f5a6"
down_revision: Union[str, None] = "a7b8c9d0e1f2"  # 0047 清理 materials 的历史遗留分类列
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

# 显式列举（**刻意不** import —— 迁移行为必须冻结，理由见模块 docstring）
_ADD_COLS = ("cate5", "cate6")

# ⚠️ **不要**写 ``DEFAULT NULL``（2026-09-12 实测踩过）：
#    PG 会把 ``DEFAULT NULL`` 固化成 server_default ``'null'::character varying``，
#    而 ``init_db`` 侧的这两列是 ``create_all`` **从模型直接建出**的 —— 模型写的是
#    ``mapped_column(String(80), default=None)``（Python 侧默认，**无** server_default），
#    两路于是不一致：``test_alembic_migration`` 的 coldef 比对报 diff，``alembic check``
#    还报 ``modify_default``。裸 ``VARCHAR(80)`` 与 0001_initial 建 cate1~cate4 的写法一致。
def upgrade() -> None:
    for col in _ADD_COLS:
        op.execute(
            f"ALTER TABLE supply_items ADD COLUMN IF NOT EXISTS {col} VARCHAR(80)"
        )


def downgrade() -> None:
    for col in _ADD_COLS:
        op.execute(f"ALTER TABLE supply_items DROP COLUMN IF EXISTS {col}")
