"""0052 应用配置表 app_settings + 清洗任务退避调度列 next_run_at

背景
----
1. **应用配置需要 DB 层**：上传清洗管线 step 4 需要 embedding 服务配置（API 地址 / 模型 /
   密钥 / 超时）。按 2026-09-17 决策（见 ``docs/embedding-service-setup.md`` §5.3）采用分层配置：

       DB 配置（UI 写入，改完即时生效） > 环境变量（部署预置） > 内置默认

   选 DB 而非纯环境变量的原因：使用者可在界面上自行切换 embedding 服务
   （如本机 LM Studio → 群晖 TEI），无需改 compose 并重启容器。

2. **清洗任务需要退避调度**：``ingest_jobs`` 原先只能「失败立即回 pending」，失败任务会
   **立刻被再次抢占**形成忙等重试。据 2026-09-17 调研（pgqueuer 的 ``execute_after`` 做法，
   见 ``deliverables/2026-09-17-ingest管线前置调研-可移植做法与源码位置.md`` §九），改为
   「失败 → 置 ``next_run_at = now() + 指数退避`` → 到期才可被再取」。

本迁移做什么
------------
1. 新建 ``app_settings`` 表（通用 key-value）：

       key         VARCHAR(64) PK     配置键（点分命名空间，如 ``embedding.api_base``）
       value       TEXT NULL          配置值；**NULL = 未被 DB 覆盖** ⇒ 回落环境变量
       updated_at  TIMESTAMPTZ        最后修改时间（DEFAULT now()）
       updated_by  INTEGER NULL       FK ``users.id`` ON DELETE SET NULL

2. ``ingest_jobs`` 增 ``next_run_at TIMESTAMPTZ NULL``（**NULL = 立即可跑**）。

设计要点
--------
- ``value`` **可空**：NULL 语义 = 「该键未被 DB 覆盖」⇒ 读配置时**回落环境变量**；
  这与「显式设为空串」（覆盖为空值）有本质区别，故**不设 NOT NULL**。
- ``updated_by`` 用 **ON DELETE SET NULL 而非 CASCADE**：配置是系统级资产 ——
  删掉某个用户不该连带丢掉整个系统的 embedding 配置。
- ``next_run_at`` **不给 server_default**：NULL 才是「立即可跑」的准确语义。
- **刻意不建 ``ix_ingest_jobs_status``**：队列表行长小、存量任务量级在几百到几千，
  取任务查询（``status='pending' AND (next_run_at IS NULL OR next_run_at <= now())`` + ``LIMIT``）
  全表扫即可；索引收益低于其写放大与维护面。将来任务量显著增长再加。

幂等性
------
本迁移**整体幂等**：建表用裸 DDL ``CREATE TABLE IF NOT EXISTS``、加列用
``ADD COLUMN IF NOT EXISTS``，重复执行均为 no-op。
（**不用** ``op.create_table``：它无幂等能力，重复执行会报错。）

与 ``init_db`` 的双真源
----------------------
- ``app_settings`` 是**新表** ⇒ ``init_db`` 的 ``Base.metadata.create_all`` 自动覆盖，无需补裸 DDL；
- ⚠️ ``ingest_jobs.next_run_at`` 是**给已存在的表加列** ⇒ ``create_all`` **不会加列**，
  必须同步在 ``app/database.py::init_db`` 的裸 DDL 清单补一条 ``ADD COLUMN IF NOT EXISTS``，
  否则「只跑过 create_all 的历史库」会在 worker 取任务时报 ``UndefinedColumnError``。
一致性由 ``tests/api/test_alembic_migration.py``（对象差分）钉住。
"""
from typing import Union

from alembic import op

revision: str = "e7a8b9c0d1e2"
down_revision: Union[str, None] = "d5e6f7a8b9c0"  # 0051 供货明细「原表格行号」
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None


def upgrade() -> None:
    # 1) 应用配置表（通用 key-value）。裸 DDL + IF NOT EXISTS ⇒ 幂等。
    #    列定义须与 app/models/settings.py::AppSetting **逐字一致**（alembic 对象差分依赖：
    #    列名 / 类型 / nullable / server_default / 主键名 / FK 名 全部参与比对）。
    #    ⚠️ 主键约束名必须用 **SQLAlchemy 默认形式 `<表名>_pkey`** —— 模型侧是
    #    `mapped_column(primary_key=True)`，`create_all` 会命名为 `app_settings_pkey`；
    #    若这里显式写成 `pk_app_settings`，则「迁移建的库」与「init_db 建的库」结构不一致，
    #    被 tests/api/test_alembic_migration.py 的对象差分抓出（本迁移首版即踩到）。
    op.execute(
        "CREATE TABLE IF NOT EXISTS app_settings ("
        "    key VARCHAR(64) NOT NULL,"
        "    value TEXT,"
        "    updated_at TIMESTAMP WITH TIME ZONE NOT NULL DEFAULT now(),"
        "    updated_by INTEGER,"
        "    CONSTRAINT app_settings_pkey PRIMARY KEY (key),"
        "    CONSTRAINT fk_app_settings_updated_by FOREIGN KEY (updated_by)"
        "        REFERENCES users (id) ON DELETE SET NULL"
        ")"
    )

    # 2) 清洗任务退避调度列（NULL = 立即可跑）
    op.execute(
        "ALTER TABLE ingest_jobs "
        "ADD COLUMN IF NOT EXISTS next_run_at TIMESTAMP WITH TIME ZONE"
    )


def downgrade() -> None:
    op.execute("ALTER TABLE ingest_jobs DROP COLUMN IF EXISTS next_run_at")
    op.execute("DROP TABLE IF EXISTS app_settings")
