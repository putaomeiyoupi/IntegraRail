"""0070 补三处缺失索引（ingest_jobs 待办队列 / contract_permission_audit 查询中心）

P2 性能项（审计报告 2026-10-02 的 P2 清单）。**仅新增索引，纯增益、无数据变更。**

背景
----
本仓的索引纪律是「**每个模型表至少有一条与最热查询口径对齐的索引**」，且
0020 已为 8 张列表主表补过 ``(contract_id, id)`` 复合索引。本次补的是
**当时漏掉的三处**，共同点是「表被高频读取，但索引与查询口径对不上」。

① ``ingest_jobs`` —— worker 的**最热查询**（`_claim_batch` / `_has_pending`，
   见 ``app/ingest/worker.py``）是::

       WHERE status = 'pending' AND (next_run_at IS NULL OR next_run_at <= now())
       ORDER BY created_at LIMIT n FOR UPDATE SKIP LOCKED

   而该表此前**只有 2 个索引**（``attachment_id`` / ``batch_id``）⇒
   过滤列 ``status`` / ``next_run_at`` 与排序列 ``created_at`` **三列均无索引**
   ⇒ 队列积压到数千行后，每轮抢占退化为全表 Seq Scan + Sort。
   worker 是长驻进程、抢占频率高，故这是本批最值得修的一处。

   ⚠️ 为什么用**部分索引**（``postgresql_where``）而不是全列复合索引：
   任务状态机有 ``pending`` / ``processing`` / ``done`` / ``failed``，
   而热查询**只关心 ``pending``** ⇒ 索引建成 ``(created_at) WHERE status='pending'``
   体积最小。

   🔴 **列序是被 EXPLAIN 实测定的，不是推测的**（2026-10-03）：
   首版写成 ``(next_run_at, created_at)`` ⇒ **规划器根本不用它**。
   在 8 万行 pending 的回滚事务里实测（``EXPLAIN (COSTS OFF)``）：

   | 索引 | worker 真实查询的执行计划 |
   |---|---|
   | ``(next_run_at, created_at) WHERE status='pending'`` | ❌ ``Seq Scan`` + ``Sort Key: created_at`` |
   | ``(created_at) WHERE status='pending'`` | ✅ ``Index Scan using …``（**无 Sort**） |

   原因：``next_run_at`` 在 pending 行上**几乎全是 NULL**（未排期）⇒ 索引首列大量重复，
   btree 无法用它提供有序性 ⇒ PG 认为「反正要 Sort，不如 Seq Scan」；
   排序列 ``created_at`` 放首位才能让 ``ORDER BY created_at LIMIT n`` **走索引有序性**。
   ⚠️ 实测还发现：把 ``next_run_at IS NULL OR next_run_at <= now()`` 整个去掉
   （只留 ``status='pending'``）规划器**仍**不用 ``(next_run_at, created_at)``
   ⇒ 证实病根是**列序**而非那个 ``OR``（``OR`` 只让 ``next_run_at`` 退化为 Filter，见下方计划）。
   ⇒ ``next_run_at`` 作为过滤条件保留在 Filter 里即可，不必进索引。

② ``contract_permission_audit`` —— 审计查询中心 ``GET /audits/contract-permissions``
   按 ``contract_type`` / ``contract_id`` / ``action`` 过滤 + ``ORDER BY id DESC`` 分页，
   而该表此前**零索引** ⇒ 表随合同授权变更持续累积（append-only，只有 ``seed --reset`` 才清）
   ⇒ 行数上万后查询中心全表扫描 + 排序。
   补 ``(contract_type, contract_id, id)``。
   ⚠️ 索引名取 ``ix_cpa_contract_type_id``（**不叫** `ix_cpa_contract`）——
   本仓已有一个 `ix_ucp_contract`（``user_contract_permission`` 表的 ``(contract_type, contract_id)``，
   见 ``app/models/acl.py:55``），两个名字只差一个中缀极易看混/看错。
   ⚠️ 刻意**不**单补 ``action``：本查询三个过滤条件**任意组合**都可能命中
   （含一个都不给、只排 ``id DESC`` 的纯分页形态），单列 ``action`` 索引
   在其它条件已用掉时用不上、只增写入成本 ⇒ 与 0020 的取舍同一逻辑：
   **只补与「最常用组合」对齐的复合索引，不给每个列都单配索引。**
   ⇒ 若将来 ``action`` 真的成为主要过滤维度，再补 ``(action, id)``（记在模型注释里）。

幂等性
------
全部用 ``CREATE INDEX IF NOT EXISTS`` ⇒ **可重复执行、不依赖 init_db 顺序**。
同时索引**同步声明在 ``app/models/`` 的 ``__table_args__``**（DDL 双真源），
保证「迁移有、ORM 元数据也有」⇒ ``init_db`` 自愈路径与 ``alembic`` 路径得到同一 schema。
"""
from alembic import op

revision = "a1b2c3d4e5f0"
down_revision = "d5e6f7a8b9c1"  # 0069_cpa_stage_id
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ① worker 待办队列：只索引「排队中」这一小部分（状态机的热区）
    #    ⚠️ 列序 = (created_at) 单列，由 EXPLAIN 实测确定（见模块 docstring 的对照表）。
    #    `next_run_at` 刻意**不入索引**：pending 行上它几乎全 NULL，首列大量重复反而
    #    让 btree 提供不了有序性 ⇒ 规划器会退回 Seq Scan + Sort（首版实测踩到）。
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_ingest_jobs_pending
        ON ingest_jobs (created_at)
        WHERE status = 'pending'
        """
    )
    # ② 审计查询中心：过滤两列 + 末列 id（让 ORDER BY id DESC 走索引）
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_cpa_contract_type_id
        ON contract_permission_audit (contract_type, contract_id, id)
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_ingest_jobs_pending")
    op.execute("DROP INDEX IF EXISTS ix_cpa_contract_type_id")
