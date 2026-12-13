"""0057 attachments 增加「非致命降级说明」列（clean_note）

背景（T2 可观测性）
------------------
VLM 转写（F7）失败 / 超时 / 判废时，`transcribe_page` 会**回落 OCR 原文**，清洗**照常成功**
（`clean_status='done'`）—— 这是**有意**的取舍（转写是增强项，绝不阻断清洗）。
但代价是：用户**完全无法察觉**「本该转写的页面静默变成了纯 OCR」。
实测（2026-09-19）：LM Studio 服务被停 ⇒ 150 张里 **17 张**静默降级，而清洗任务**全部报告成功**。

为什么不复用 `clean_error`
--------------------------
`clean_error` 的语义是「清洗**失败**原因」，且 `pipeline.process_attachment` 在
**清洗成功时会把该列置 `None`** ⇒ 往成功态附件写降级说明，必被下一次清洗抹掉。

列语义
------
`clean_note TEXT NULL` —— 「清洗**成功**但过程中发生降级」的说明，目前唯一来源是 VLM 转写。
清空时机与 `clean_error` 一致：**每次清洗开始时清空**，成功时按需写入。

幂等性
------
`ADD COLUMN IF NOT EXISTS` + 可空无默认 ⇒ 本迁移幂等，且不重写全表。

与 `init_db` 的双真源
--------------------
生产 entrypoint = 先 alembic 再 init_db 取并集；本迁移对应
`app/database.py::init_db` 的「已存在表补列」清单同步补一条 `("attachments", "clean_note", "TEXT")`。
⚠️ 可空列**不要写 DEFAULT** —— 两侧字面量必须逐字一致，否则
`tests/api/test_alembic_migration.py`（对象差分）会抓出来。
"""
from typing import Union

from alembic import op

revision: str = "4d5e6f708192"
down_revision: Union[str, None] = "3c4d5e6f7081"  # 0056 ingest_jobs.mode


def upgrade() -> None:
    op.execute("ALTER TABLE attachments ADD COLUMN IF NOT EXISTS clean_note TEXT")


def downgrade() -> None:
    # 回滚只删列：降级说明是**展示用**附加信息，丢失不影响任何业务语义。
    op.execute("ALTER TABLE attachments DROP COLUMN IF EXISTS clean_note")
