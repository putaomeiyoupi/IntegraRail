"""0055 清洗块记录「生成它的向量模型」（attachment_clean_chunks.embedding_model）

背景
----
向量检索的前提是「查询向量与库内向量**在同一向量空间**」。换 embedding 模型后，
新查询向量与旧库内向量**不在同一空间**，余弦距离失去意义 —— 而**它不报错**，
检索会「看起来正常工作」但结果静默错乱（比崩溃更难发现）。

在此之前，库内向量是哪个模型算出来的**没有任何记录** ⇒ 「是否需要重洗」只能靠人记得。
本迁移把这件事变成**系统可判**的事实。

为什么按「块」存，而不是一个全局标记（`app_settings` 里的 applied_model）
--------------------------------------------------------------------------
因为系统**允许单文件重新清洗**（`POST /attachments/{id}/reclean` 与批量版）⇒
随时可能出现「一部分块是新模型、一部分是老模型」的**混合态**。
全局标记在这种情形下必然撒谎（说"已是最新"，实际有老块；或说"需重洗"，实际只有个别块）。
按块存 ⇒ **任何时刻都准确**，并且让「只重算向量」这条快路径能**精确挑出**过期块。
（代价是每块多一个短字符串；当前全库 1163 块，可忽略。）

为什么**不**同时存维度（applied_dim）
------------------------------------
维度由 `attachment_clean_chunks.embedding` 的列类型 `vector(1024)` **钉死**
（`app/models/library.py::EMBED_DIM` 为真源），且 `embed.probe` 在启动自检里
比对服务返回维度与 `EMBED_DIM`，不一致**拒绝启动** ⇒ 维度**无法静默漂移**。
再存一份就是冗余真源，反而会与列类型分叉。故只存模型名。

NULL 语义
---------
`NULL` = **指纹未知**（本功能上线前入库的块）。读取方按「**可能过期**」处理（保守），
于是首次上线时提示条会显示「需重洗」，而不是谎报「已是最新」。

写入点
------
均在 `app/ingest/pipeline.py`：全流程落块时写 `cfg.model`（当次实际使用的模型）。
⚠️ 迁移 **0056** 又加了第二处 —— `reembed_attachment`（只重算向量）也必须写，
否则"重算过了"在指纹上**看不出来**，界面会一直提示需重洗。

幂等性
------
`ADD COLUMN IF NOT EXISTS`（PG 原生支持，重复执行是 no-op），本迁移整体幂等。

与 `init_db` 的双真源
--------------------
生产 entrypoint = 先 alembic 再 init_db 取并集；本迁移对应
`app/database.py::init_db` 的「已存在表补列」清单同步补一条
（存量库只跑过 create_all 时兜底，否则读取该列会 `UndefinedColumnError`）。
一致性由 `tests/api/test_alembic_migration.py`（对象差分）钉住。
"""
from typing import Union

from alembic import op

revision: str = "2b3c4d5e6f70"
down_revision: Union[str, None] = "1a2b3c4d5e6f"  # 0054 入队人（created_by）


def upgrade() -> None:
    op.execute(
        "ALTER TABLE attachment_clean_chunks "
        "ADD COLUMN IF NOT EXISTS embedding_model VARCHAR(64)"
    )


def downgrade() -> None:
    # 回滚只删列，**不动块数据**；重建后「向量由哪个模型生成」的信息丢失
    # （回落为「指纹未知」⇒ 读取方按可能过期处理）。
    op.execute("ALTER TABLE attachment_clean_chunks DROP COLUMN IF EXISTS embedding_model")
