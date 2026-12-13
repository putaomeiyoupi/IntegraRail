"""0058 清洗可观测性 + 批次标识：ingest_jobs.batch_id ＋ attachments.clean_detail

背景 ①（D26，2026-09-20）—— 标题栏批次口径不可靠
------------------------------------------------
标题栏「已处理 a / 需处理 b」用「**最近一次入队**」圈定批次，原判据 =
``created_at == max(created_at)``，依赖 PG ``now()`` 是**事务时间**（同事务入队共享时间戳）。

⚠️ **该判据本身没错**（实测 dev 库中 ``2026-09-20 13:14:22.074844+00:00`` 一组确有 **6 条**任务），
批量重洗路径（一次事务 + ``add_all``）本来就是准的。**真正的缺陷在上传路径**：
``frontend/js/library_upload.js`` 是**逐文件发请求**（``for … await apiFile(...)``）⇒
一次选 N 个文件 = **N 个独立事务 = N 个"批"** ⇒ 标题栏只反映**最后一个**（分母恒为 1）。

改法 = **显式批次号**：一次用户动作（上传 / 单条重洗 / 批量重洗 / 全量重洗）共用一个
``batch_id``，**不再依赖「事务时间即批」这一脆弱语义**（否则日后有人为"单文件进度条"把上传改回
逐条提交，缺陷会**静默复发**）。

背景 ②（D20a，2026-09-20）—— 清洗过程明细只进日志
--------------------------------------------------
``clean_stats``（去页眉 / PII 脱敏 / 段落去重计数）＋ 抽取字符数 ＋ 切块数**每次清洗都算出来了**，
但只写进 ``pipeline.py`` 的 ``logger.info`` ⇒ 用户看不到「这个文件到底怎么清洗的」。
落一列即可在前端展示，**零新增埋点**（区别于 D20b：抽取"路径"目前根本没被采集，需另立项）。

列语义
------
- ``ingest_jobs.batch_id VARCHAR(36) NULL`` —— 同一次用户动作入队的任务共享同一 UUID。
  **NULL = 本功能上线前的历史行** ⇒ 读取方（``routers/ingest.py::get_progress``）**回落到旧的
  ``created_at == max(created_at)`` 口径**，故历史行为逐字不变。
- ``attachments.clean_detail TEXT NULL`` —— 清洗结果摘要的 **JSON 文本**。
  ⚠️ 刻意与 ``attachment_clean_chunks.meta_json`` **同构（TEXT 存 JSON，不用 JSONB）**：
  本项目已有的 JSON 列就是这个形态，改方言会引入两套约定。
  清空/写入时机与 ``clean_note`` 一致（**每次清洗开始时清空**、结束时按需写入）。

幂等性 / 双真源
--------------
``ADD COLUMN IF NOT EXISTS`` ＋ 可空无默认 ⇒ 幂等且不重写全表。
生产 ``entrypoint.sh`` = 先 alembic 再 ``init_db`` 取并集；本迁移对应 ``app/database.py``
的「已存在表补列」清单同步补两行 ＋ 索引清单补一行（``ix_ingest_jobs_batch_id``）。
⚠️ 两侧字面量必须**逐字一致**，否则 ``tests/api/test_alembic_migration.py``（对象差分）会抓出来。
"""
from typing import Union

from alembic import op

revision: str = "5e6f7081a293"
down_revision: Union[str, None] = "4d5e6f708192"  # 0057 attachments.clean_note


def upgrade() -> None:
    op.execute("ALTER TABLE ingest_jobs ADD COLUMN IF NOT EXISTS batch_id VARCHAR(36)")
    # 批次过滤是 `get_progress` 的高频路径（标题栏轮询）⇒ 建索引。
    # ⚠️ 名字须与 ORM `index=True` 的默认命名逐字一致（`ix_<表>_<列>`），否则对象差分报差异。
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_ingest_jobs_batch_id ON ingest_jobs (batch_id)"
    )
    op.execute("ALTER TABLE attachments ADD COLUMN IF NOT EXISTS clean_detail TEXT")


def downgrade() -> None:
    # 回滚只删列：两者都是**展示/统计用**附加信息 —— 批号丢了只影响标题栏口径（会回落旧逻辑），
    # 清洗明细丢了只影响「过程透明」，都不影响任何业务语义与检索结果。
    op.execute("DROP INDEX IF EXISTS ix_ingest_jobs_batch_id")
    op.execute("ALTER TABLE ingest_jobs DROP COLUMN IF EXISTS batch_id")
    op.execute("ALTER TABLE attachments DROP COLUMN IF EXISTS clean_detail")
