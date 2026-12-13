"""0072 ingest_jobs 的「同一附件至多一个活跃任务」部分唯一索引

审计报告 2026-10-02 的 P6 批次 A 组第 4 条（medium「后端 · 状态机与边界」）。

⚠️ **审计的文件归属有误**：报告写「``app/routers/matching.py:962`` 的 ``_reclean_core``」，
   但 `_reclean_core` 实际在 **`app/routers/attachments.py:897`**；
   `matching.py:962` 附近是 `list_matches`（另一个端点）。
⇒ **按函数名定位，不按报告给的行号**（行号会随提交漂移，函数名不会）。

问题
----
``app/routers/attachments.py:982`` 的注释承诺「**重复点击 / 并发点击都安全**」，
而 ``_reclean_core`` 的实现是**「先查后插」**::

    active = await db.scalar(select(IngestJob.id).where(attachment_id == …, status in (…)))
    if active is not None: return "already_active"
    db.add(IngestJob(…))          # ← 两个并发请求可双双通过上面那个 SELECT

⇒ 并发点击会为**同一附件**插入**两条** pending 任务 ⇒ worker 会**重复清洗**同一附件
（浪费算力，且第二次清洗的 chunk 回写可能与第一次交错）。
⇒ 注释承诺与实现不符 —— 这比「没写注释」更危险。

修法：DB 层兜底（**不改应用逻辑**）
--------------------------------
加**部分唯一索引**：同一 ``attachment_id`` 下，``status IN ('pending','processing')``
的行**至多一条**。

⚠️ 为什么用**部分**索引而不是全表唯一索引：
   任务状态机有 ``pending`` / ``processing`` / ``done`` / ``failed``，
   而「至多一个活跃」**只约束活跃态** —— ``done`` / ``failed`` 的历史任务要**允许重复**
   （同一附件被重洗多次是完全正常的业务，``reclean`` 端点就是干这个的）。
   若建成 ``UNIQUE(attachment_id)``，第二次重洗就会因为历史行而**永远失败**。

⚠️ 冲突时的行为：插入撞唯一索引 ⇒ 抛 ``IntegrityError`` ⇒ 由 ``_reclean_core`` 的调用方
   翻成「已有活跃任务」（幂等语义），**不是** 500。
   ⇒ 应用层「先查后插」保留（它负责给友好文案与 ``already_active`` 返回码），
   本索引只兜**并发窗口** —— 与 P5 A-1/A-2 的「应用层判重 + DB 约束」配套同款思路。

前置检查（只读，跑完即删的探针；**结论已回写到本文件**）
--------------------------------------------------------
dev 库实测（2026-10-03）：``ingest_jobs`` 共 171 行，状态分布 ``done`` 171、
活跃态（pending/processing）**0** 行；
按 ``(attachment_id) WHERE status IN ('pending','processing')`` 分组统计
**重复组 = 0** ⇒ 加索引不会失败。

⚠️ 若在**别的库**（生产/恢复）上跑本迁移，且存在活跃期重复 ⇒ 会失败
⇒ 故迁移内**先自查再报错**（不静默跳过、**不自动删数据** —— 删任务行会丢清洗历史）。
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision: str = "e7a9b2c4d6e8"
down_revision: str = "b8c9d0e1f2a3"

#: 活跃态（与 ``app/ingest/worker.py`` 的状态机一致：pending → processing → done/failed）
ACTIVE_STATUSES: tuple[str, ...] = ("pending", "processing")

INDEX_NAME = "uq_ingest_jobs_active_attachment"


def _assert_no_duplicates() -> None:
    """加索引前**自查**活跃期是否已有重复；有则报错并说明怎么办。

    ⚠️ **绝不自动删** —— 删 job 行会丢清洗历史，属破坏性操作。
    ⚠️ 必须包 ``sa.text(...)``：Alembic 的连接代理把裸字符串当 SQLAlchemy
    可执行对象处理 ⇒ ``ObjectNotExecutableError``（0071 已踩过，见其 docstring）。
    """
    conn = op.get_bind()
    statuses = ", ".join(f"'{s}'" for s in ACTIVE_STATUSES)
    rows = conn.execute(sa.text(
        "SELECT attachment_id, count(*) FROM ingest_jobs "
        f"WHERE status IN ({statuses}) "
        "GROUP BY attachment_id HAVING count(*) > 1 LIMIT 5"
    )).fetchall()
    if rows:
        sample = "\n".join("    " + str(tuple(r)) for r in rows)
        raise RuntimeError(
            f"[0072] ingest_jobs 存在**活跃期重复**（同一附件多条 pending/processing）"
            f"⇒ 部分唯一索引无法创建。\n{sample}\n"
            f"    请**人工**决定保留哪一条（其余可等 worker 跑完自然离开活跃态，"
            f"或确认无用后手工置为 failed）；本迁移刻意不自动改数据。"
        )


def upgrade() -> None:
    _assert_no_duplicates()
    statuses = ", ".join(f"'{s}'" for s in ACTIVE_STATUSES)
    op.execute(
        f"CREATE UNIQUE INDEX IF NOT EXISTS {INDEX_NAME} "
        f"ON ingest_jobs (attachment_id) WHERE status IN ({statuses})"
    )


def downgrade() -> None:
    op.execute(f"DROP INDEX IF EXISTS {INDEX_NAME}")
