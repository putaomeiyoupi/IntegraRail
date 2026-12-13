"""0056 ingest_jobs 增加「任务粒度」列（mode）

背景
----
换 embedding 模型后必须让库内向量重算（否则查询向量与库内向量不在同一空间，检索**静默不准**）。
但重算有两种**代价差极大**的做法：

- **全流程**（`extract → clean → chunk → embed`）：重跑 OCR/解析，慢（扫描件数秒/页）；
- **只重算向量**（读回**已有**块重新编码）：文本一字不变，快 —— 换模型场景**只需要这个**。

若两种都塞进同一条队列而无标记，worker 无从分辨该走哪条 ⇒ 本迁移加 `mode` 区分。

为什么 `vectors_only` 也要走队列（而不是在 HTTP 请求里同步跑完）
----------------------------------------------------------------
- **大库会在请求里超时**：块数量级上万时，重新编码要数分钟，HTTP 请求等不起，用户一关页面就看不到结果；
- **队列已有的一整套能力可直接复用**：抢占（`FOR UPDATE SKIP LOCKED`）、失败**指数退避重试**、
  超时回收、以及**标题栏的批次进度**（`batch_done`/`batch_total` 本来就是按 job 统计的）。
⇒ 代价只是「多加一个字符串列 + worker 里一个分派分支」，收益是运维语义与全流程完全一致。

NULL / 存量语义
---------------
`NOT NULL DEFAULT 'full'`：存量行（迁移前的任务）**都是全流程任务**，填 `full` 语义正确，
无需人工回填；同时避免"三态"（NULL 意为未标记）带来的分支。

幂等性
------
`ADD COLUMN IF NOT EXISTS` + 带 `DEFAULT` 的常量列（PG 11+ 走 fast default，不重写全表），
本迁移整体幂等。

与 `init_db` 的双真源
--------------------
生产 entrypoint = 先 alembic 再 init_db 取并集；本迁移对应
`app/database.py::init_db` 的「已存在表补列」清单同步补一条。
⚠️ `DEFAULT` 必须**带引号**写在类型串里（`VARCHAR(16) NOT NULL DEFAULT 'full'`）——
模型侧是 `server_default=text("'full'")`，两侧字面量必须逐字一致，否则
`tests/api/test_alembic_migration.py`（对象差分）会抓出来。
"""
from typing import Union

from alembic import op

revision: str = "3c4d5e6f7081"
down_revision: Union[str, None] = "2b3c4d5e6f70"  # 0055 块级向量指纹


def upgrade() -> None:
    op.execute(
        "ALTER TABLE ingest_jobs "
        "ADD COLUMN IF NOT EXISTS mode VARCHAR(16) NOT NULL DEFAULT 'full'"
    )


def downgrade() -> None:
    # 回滚只删列，**不动任务行**；重建后所有任务都会按全流程处理
    # （`vectors_only` 任务会退化为全流程重跑 —— 结果正确但更慢）。
    op.execute("ALTER TABLE ingest_jobs DROP COLUMN IF EXISTS mode")
