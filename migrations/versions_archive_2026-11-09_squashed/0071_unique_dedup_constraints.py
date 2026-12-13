"""0071 明细与计价期数的 DB 唯一约束（把「先查后插」下沉到数据库）

审计报告 2026-10-02 的 P5 批次 A 组第 1/2 条（medium「后端 · 数据一致性」）。
**纯加约束，无数据变更**（落地前已只读统计：四张表的现存重复均为 **0**，见下「前置检查」）。

四条约束
--------
============================  ==================================  ==============================
约束                          表                                  判重键
============================  ==================================  ==============================
``uq_supply_items_dedup``     ``supply_items``                   (contract_id, material_id, cate1..6)
``uq_purchase_items_dedup``   ``purchase_items``                 (contract_id, material_id)
``uq_pricing_applies_period``      ``pricing_applies``           (contract_id, period)
``uq_purchase_pricing_applies_period`` ``purchase_pricing_applies`` (contract_id, period)
============================  ==================================  ==============================

⚠️ 判重口径现在是**四处一致**（本迁移落地前并不是）
----------------------------------------------------------------
落地前项目有**两套互相矛盾的判重口径**，是「唯一约束」这条建议**无法直接执行**的原因：

* ``POST /supply-contracts/{cid}/items``（**逐条加明细**）走
  ``_check_supply_item_duplicate`` ⇒ 判重「同合同 + 同物资 + 同分类链」。
* ``POST /supply-contracts``（**建合同时批量带 items**）原先**完全没有判重**
  （就是 ``for it in payload.items: db.add(...)``）⇒ 同物资多行一直能落库。

**A/B 定位过程**（值得留档，因为它决定了「该不该由 agent 拍板」）：
首版只加约束 ⇒ **18 个既有用例变红**（建合同直接 500）。我第一反应是「约束太严、收窄一点」，
但那是**为了让测试绿而改业务语义**。改做 A/B：把本批改动**逐个还原到上一提交**后，
**那 18 个用例仍然红** ⇒ 证明与并发无关，而是口径矛盾。
⇒ **上报业务方拍板**：确认「同一合同不允许出现两条相同物资 + 相同分类的明细」。
⇒ 本次据此：① 给**批量建合同**路径补上判重（`supply.py` / `purchase.py`，
  判在**插入前**，只比 payload 内部）；② 再加这两条约束。
⇒ Excel 导入路径（``import_supply_items`` / ``import_purchase_items``）**原本就判重**
  （用 ``cate_key`` 且插入后把键加回 ``existing_keys``，能拦**文件内**重复）⇒ 无需改动。

🔴 两条可空性陷阱（首版各踩一次）
---------------------------------
* ``supply_items.cate1..cate6`` 是**可空自由文本**（前端选的分类快照），而 PostgreSQL 的
  UNIQUE **默认把 NULL 视为互不相等**（``NULLS DISTINCT``）
  ⇒ ``(cid, mat, NULL, NULL, …)`` 插两次**都不冲突** ⇒ 重复行照样进得来，
  **而应用层判重（``cate_key`` 把 None/空串视为等价）会把它们当重复拦下** ⇒ 两套口径打架。
  ⇒ 必须写 ``UNIQUE NULLS NOT DISTINCT``（PG 15+；本机 18.4 支持）。
  **实证**（回滚事务内插入实验）：普通 UNIQUE 会放过「分类全 NULL」的两条重复，
  ``NULLS NOT DISTINCT`` 拦下；且**分类不同**的同物资**不会被误杀**。
* ``purchase_items`` **没有分类列**（实测：该表只有 id/contract_id/material_id…），
  键完全非空 ⇒ 普通 UNIQUE 即可。

⚠️ 「计价期数」是**两张物理表**（首版只覆盖一张 ⇒ 自查代码本身也漏检）
----------------------------------------------------------------
``pricing_applies``（供货侧）与 ``purchase_pricing_applies``（**采购侧独立表**）
共用同一个业务概念，但**表不同**。首版只查/只建了前者
⇒ 等于采购侧的并发重复期数没兜住。
⇒ **教训：判「某业务概念有几张表」时按表名逐张确认，别按概念名想当然。**
⚠️ 这两条**不需要** ``NULLS NOT DISTINCT``：``period`` 两表皆 NOT NULL（实测）。

前置检查（只读，跑完即删的探针；**结论已回写到本文件**）
--------------------------------------------------------
dev 库实测（PostgreSQL 18.4，2026-10-03）：

======================  ==========  ========  ==============================
表                      行数        重复组    判重键
======================  ==========  ========  ==============================
``supply_items``        12          **0**     (contract_id, material_id, cate1..6)
``purchase_items``      6           **0**     (contract_id, material_id)
``pricing_applies``     3           **0**     (contract_id, period)
``purchase_pricing_applies`` 4     **0**     (contract_id, period)
======================  ==========  ========  ==============================

⇒ **无重复行** ⇒ 加约束不会失败。
⚠️ 若在**别的库**（生产/恢复）上跑本迁移，仍可能因存在重复而失败
⇒ 迁移内**先自查再报错**（不静默跳过、**不自动删数据** —— 删明细会影响金额分摊与计价）。
⚠️ 判重统计必须用 ``coalesce(cate,'')` 归一化，否则「一条 NULL + 一条空串」会被算成两组。

迁移不变量
----------
* 幂等：四条均 ``CREATE UNIQUE INDEX IF NOT EXISTS``。
* 可回滚：``DROP INDEX IF EXISTS`` 对称（唯一约束靠索引实现）。
* **不改数据**；若库中已有重复，**明确报错并说明怎么办**，绝不自动删。
* 查库语句包 ``sa.text(...)``：Alembic 的连接代理会把**裸字符串**当 SQLAlchemy
  可执行对象 ⇒ 抛 ``ObjectNotExecutableError``（本轮连踩两次）。
  同项目既有迁移（0049 / 0060）一律用 ``bind.execute(sa.text(...))``。
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "b8c9d0e1f2a3"
down_revision: str = "a1b2c3d4e5f0"

#: 判重键里的分类列（层级上限 6 = ``app/cate_levels.py::MAX_CATE_LEVEL`` 的单一真源；
#: 这里是 DDL，不能 import 应用代码，故显式列出 6 个并由守卫钉住「与 MAX_CATE_LEVEL 一致」）。
CATE_COLS: tuple[str, ...] = ("cate1", "cate2", "cate3", "cate4", "cate5", "cate6")

SUPPLY_KEY = "supply_items (contract_id, material_id, " + ", ".join(CATE_COLS) + ")"
PURCHASE_KEY = "purchase_items (contract_id, material_id)"
PRICING_KEY = "pricing_applies (contract_id, period)"
PURCHASE_PRICING_KEY = "purchase_pricing_applies (contract_id, period)"


def _assert_no_duplicates() -> None:
    """加约束前**自查**是否已有重复行；有则报错并给出处置建议。

    ⚠️ **绝不自动删除** —— 删数据是破坏性操作，必须由使用者亲自决定。
    迁移里 fail loudly 比「悄悄跳过」安全：后者会让约束根本没建，而报表显示「已迁移」。

    ⚠️ 判据用**显式列名**而非 ``GROUP BY 1,2,3``，且必须包 ``sa.text(...)``。
    ⚠️ 分类列要 ``coalesce(cate,'')` 归一化，与 ``cate_key``「空串与 None 等价」一致。
    """
    conn = op.get_bind()
    norm = ", ".join(f"coalesce({c}, '')" for c in CATE_COLS)
    checks = (
        (
            "supply_items",
            f"contract_id, material_id, {norm}",
            "SELECT contract_id, material_id, " + norm + ", count(*) "
            "FROM supply_items GROUP BY contract_id, material_id, " + norm
            + " HAVING count(*) > 1 LIMIT 5",
        ),
        (
            "purchase_items",
            "contract_id, material_id",
            "SELECT contract_id, material_id, count(*) "
            "FROM purchase_items GROUP BY contract_id, material_id "
            "HAVING count(*) > 1 LIMIT 5",
        ),
        (
            "pricing_applies",
            "contract_id, period",
            "SELECT contract_id, period, count(*) "
            "FROM pricing_applies GROUP BY contract_id, period "
            "HAVING count(*) > 1 LIMIT 5",
        ),
        (
            # ⚠️ 采购侧计价申请是**独立的一张表**（首版漏了它）
            "purchase_pricing_applies",
            "contract_id, period",
            "SELECT contract_id, period, count(*) "
            "FROM purchase_pricing_applies GROUP BY contract_id, period "
            "HAVING count(*) > 1 LIMIT 5",
        ),
    )
    for table, key_desc, sql in checks:
        rows = conn.execute(sa.text(sql)).fetchall()
        if rows:
            sample = "\n".join("    " + str(tuple(r)) for r in rows)
            raise RuntimeError(
                f"[0071] {table} 已存在重复行（判重键 = {key_desc}）⇒ 唯一约束无法创建。\n"
                f"{sample}\n"
                f"    请**人工**决定如何合并/删除后再重跑本迁移；"
                f"本迁移刻意不自动删数据（删明细会影响金额分摊与计价）。"
            )


def upgrade() -> None:
    _assert_no_duplicates()
    # ① 供货明细：分类链 + 物资 ⇒ **必须** NULLS NOT DISTINCT（分类列可空，
    #    否则两条「分类全 NULL」的同物资明细都能插进来 ⇒ 与应用层判重打架）
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_supply_items_dedup "
        f"ON {SUPPLY_KEY} NULLS NOT DISTINCT"
    )
    # ② 采购明细：无分类列，键全非空 ⇒ 普通 UNIQUE
    op.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS uq_purchase_items_dedup ON {PURCHASE_KEY}")
    # ③ 计价期数（供货侧）：period NOT NULL ⇒ 普通 UNIQUE
    op.execute(f"CREATE UNIQUE INDEX IF NOT EXISTS uq_pricing_applies_period ON {PRICING_KEY}")
    # ④ 计价期数（采购侧**独立表**）：同键
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_purchase_pricing_applies_period "
        f"ON {PURCHASE_PRICING_KEY}"
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS uq_supply_items_dedup")
    op.execute("DROP INDEX IF EXISTS uq_purchase_items_dedup")
    op.execute("DROP INDEX IF EXISTS uq_pricing_applies_period")
    op.execute("DROP INDEX IF EXISTS uq_purchase_pricing_applies_period")
