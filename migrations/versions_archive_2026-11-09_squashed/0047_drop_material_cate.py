"""0047 清理物资主数据的历史遗留分类列 materials.cate1~cate4

背景
----
``Material.cate1~cate4`` 是 **2026-09-01「物资分类下沉为合同级」改造的遗漏残留**。

- 改造**前**：供货明细的分类由**物资库带出** —— 物资库维护四级分类，选物资时自动带入明细。
- 改造**后**：明细改由 ``SupplyItem`` 自己从**合同级分类树**（``categories`` 表，见 0023 / 0024）选择，
  前端 ``fillSiFromMat()`` 不再带出分类 ⇒ 物资库的 ``cate1~cate4`` **失去唯一写入方**。

那次改造只清理了 ``categories`` 表与明细侧（见 ``docs/system_design_category_contract_scope.md``，
全文未提 Material），这 4 列连同其读取分支被遗留至今 —— 属于遗漏，不是设计决策。

为什么必须清
------------
① ``MaterialCreate`` / ``MaterialRead`` / ``MaterialUpdate`` 三个 schema 仍暴露 ``cate1~cate4``
   ⇒ **API 层理论上仍可写入**，造成「物资库看起来能配四级分类」的误导（实际前端从不传、库内全空）。
② 三处读取分支仍在**回退读它**：供货合同详情（两处）、供货明细导出、采购侧匹配候选分类。
   代码层已在本次一并清理，本迁移负责**对齐存量库的物理结构**。

清理前实测（2026-09-12，本机开发库）
------------------------------------
    materials 总行数        : 8
    category 非空           : 8        ← 有意保留（物资自身归类）
    cate1~cate4 非空        : 0 0 0 0  ← 零数据

⇒ **无数据风险**，删列不会丢失任何信息。

⚠️ 与「物资类别」的区别（勿混淆）
---------------------------------
``materials.category``（单字段）配套**「物资类别树」**（``parties.py::stage_material_category_leaf``，
D-19）是**物资自身的归类体系**；与供货合同的**合同级四级分类**（``categories`` 表）是两套独立设计。
**本迁移不触碰 category，也不触碰 categories 表与 SupplyItem.cate1~4。**

幂等性
------
PG 原生 ``DROP COLUMN IF EXISTS`` 天然幂等（第二次起发 ``NOTICE ... skipping``，不是 ERROR）。
与 ``app/database.py::init_db`` 中的同名 DROP **双真源一致**：alembic 管迁移链，``init_db`` 兜底
（生产 entrypoint 先 alembic 再 init_db 取并集）。

downgrade
---------
按原类型加回 4 列（``VARCHAR(80) NULL``）。**原数据无法恢复** —— 但删前列内即为全空，实际无损失。
"""
from typing import Union

from alembic import op

revision: str = "a7b8c9d0e1f2"
down_revision: Union[str, None] = "e0f1a2b3c4d5"  # 0046 清理退役权限码
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

# 显式列举（**刻意不** import app.models —— 迁移行为必须冻结在写下它的那一刻）
_COLS = ("cate1", "cate2", "cate3", "cate4")


def upgrade() -> None:
    for col in _COLS:
        op.execute(f"ALTER TABLE materials DROP COLUMN IF EXISTS {col}")


def downgrade() -> None:
    for col in _COLS:
        op.execute(
            f"ALTER TABLE materials ADD COLUMN IF NOT EXISTS {col} VARCHAR(80) DEFAULT NULL"
        )
