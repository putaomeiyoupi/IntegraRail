"""0059 摘掉 `app_settings.updated_by` 的外键 —— 让「保留配置」的承诺真正成立（R-0088）

问题
----
`app_settings.updated_by` 原本建了 `FK → users(id) ON DELETE SET NULL`，模型注释写的是
「删掉某个用户不该连带丢掉整个系统的 embedding 配置」。**意图是对的**，但**选的机制盖不住
`TRUNCATE`**：`TRUNCATE ... CASCADE` **不走行级 `ON DELETE` 动作**，而是**直接把引用表整表清空**。

而 `users` 在 `app/seed.py::_RESET_TABLES` 内 ⇒ 执行 `python -m app.seed --reset` 时，
`app_settings` 的 **19 行 AI 服务配置（embedding / rerank / vision / table 共 7 个功能域）
会被全部清掉**（实测：事务内执行与 `_reset_data` 逐字同形的语句后 ROLLBACK、逐表回读一致）
—— 与注释承诺**正好相反**，且**不报错**，配置静默回落默认值。

改法
----
**摘掉这条 FK**，让 `updated_by` 回归「纯整数溯源」。这与本仓**既有定论完全一致** ——
`app/database.py::init_db` 中 `numbering_templates.updated_by` 的注释原话：

    ⚠️ ``numbering_templates.updated_by`` **刻意不建 FK**（纯整数溯源）——本表保留在
       seed --reset 清空清单之外，若建 FK→users，TRUNCATE users CASCADE 会连带清空模板行。

`app_settings`（迁移 0052）晚于它，等于**重踩了同一个坑**；本迁移把它拉回同一约定。

代价（可控且已知）
----------------
失去「DB 级保证 `updated_by` 指向真实用户」。但该列本就 **nullable**、**只用于溯源**，
且 `--reset` 清空 `users` 后必然留下悬空 id —— 这正是 `numbering_templates` 早已接受的代价。

幂等 / 双真源
------------
- `DROP CONSTRAINT IF EXISTS` ⇒ **幂等**，重复执行为 no-op。
- ⚠️ 必须**同时**改模型 `app/models/settings.py`（去掉 `ForeignKey(...)`）：
  `create_all`（`init_db` 路径）由模型驱动，本迁移负责「**已存在**的库」。
  两处收敛到同一 schema，否则 `tests/api/test_alembic_migration.py` 的对象差分
  （迁移建库 vs `init_db` 建库）会报差异。
- `init_db` 的「补列」清单**不需要**改动：本迁移是**删约束**，不是加列。
"""
from typing import Union

from alembic import op

revision: str = "7c1d2e3f4a5b"
down_revision: Union[str, None] = "5e6f7081a293"  # 0058 ingest_jobs.batch_id + attachments.clean_detail


def upgrade() -> None:
    # 幂等：约束不存在时同样是 no-op。
    op.execute("ALTER TABLE app_settings DROP CONSTRAINT IF EXISTS fk_app_settings_updated_by")


def downgrade() -> None:
    # 回滚 = 恢复「DB 级引用完整性」。⚠️ 两步都要：
    #  ① 历史行可能已有**悬空** updated_by（指向已被 --reset 清掉的 users）—— 先置 NULL，
    #     否则 ADD CONSTRAINT 直接失败；置 NULL 也与原 `ON DELETE SET NULL` 语义一致。
    #  ② 约束可能已存在（重复回滚）⇒ DO 块保证幂等。
    op.execute(
        "UPDATE app_settings SET updated_by = NULL"
        " WHERE updated_by IS NOT NULL AND updated_by NOT IN (SELECT id FROM users)"
    )
    op.execute(
        """
        DO $$
        BEGIN
          IF NOT EXISTS (
            SELECT 1 FROM pg_constraint WHERE conname = 'fk_app_settings_updated_by'
          ) THEN
            ALTER TABLE app_settings
              ADD CONSTRAINT fk_app_settings_updated_by
              FOREIGN KEY (updated_by) REFERENCES users (id) ON DELETE SET NULL;
          END IF;
        END $$;
        """
    )
