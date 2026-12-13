"""0054 ingest_jobs 增加「入队人」列（created_by）

背景
----
「向量化进度」原为**全库**口径。2026-09-18 用户提问暴露一个缺陷：两个账号同时触发重新清洗时，
标题栏的 `batch_done` / `batch_total`（「已处理 a / 需处理 b」）取的是**全库最近一次入队批次**
⇒ **先提交的人看到的是对方的数字**。隔离库实测（甲提交 3 条、乙提交 2 条，两批都已完成）：

```
甲(admin) 看到  done=5, batch_total=2   ← 这个 2 是【乙】的批次
乙       看到  done=5, batch_total=2   ← 两人数字一模一样
甲的 3 条体现为 batch_total=3 -> False（完全不见）
```

根因：`ingest_jobs` **没有 actor 信息** ⇒ 队列根本不知道是谁入的队。
⚠️ 注意 `attachments.created_by` **帮不上忙** —— 它表示「**谁上传的文件**」，
**不是**「谁点的重新清洗」；重洗别人的文件时它会指错人。

本迁移做什么
------------
`ingest_jobs` 增 `created_by INTEGER NULL` = **入队时的操作人**（`users.id`）。

设计要点
--------
- **可空、无 FK、无索引**，与 `attachments.created_by` **完全同构**（该列在 attachments 上
  也是裸 `INTEGER`、nullable、无 FK —— 实测 `information_schema` 确认，项目惯例照搬）。
  ⚠️ 刻意**不加 FK**：用户被删时**队列不应被级联删除**（任务还得跑完）；历史 actor 悬空
  只影响「我的任务」的归属显示，不影响任务本身。
- **存量行一律 NULL** ⇒ 老任务对**任何人**都不算「我的」（只有 admin 的「全库」视角仍能看到）。
  这是可接受的：标题栏只关心**当前/最近批次**，而老批次早已收尾。
- 过滤口径见 `routers/ingest.py::get_progress`：`admin`（`user:manage`）看全库、`scope="all"`；
  其他人只看自己入的队、`scope="mine"`。前端据此在文案上区分「全库 / 我的」。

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

revision: str = "1a2b3c4d5e6f"
down_revision: Union[str, None] = "f8b9c0d1e2f3"  # 0053 MCP 明文开关
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None


def upgrade() -> None:
    op.execute("ALTER TABLE ingest_jobs ADD COLUMN IF NOT EXISTS created_by INTEGER")


def downgrade() -> None:
    # 回滚只删列，**不动任务行**；重建后「我的任务」归属信息丢失
    # （回落为「只有 admin 的全库视角可见」）。
    op.execute("ALTER TABLE ingest_jobs DROP COLUMN IF EXISTS created_by")
