# -*- coding: utf-8 -*-
"""打印批次：多记录合并套打的追溯底座（print_batches + print_batch_records + print_logs 两列）

Revision ID: e3f4a5b6c7d8
Revises: d1e2f3a4b5c6
Create Date: 2026-09-28

背景（`R-0163` 阶段 2；决策见 `R-0165` / `R-0166`）
--------------------------------------------------
套打支持「一次勾选多条记录、合并打到一张单上」后，二维码改**整单合并一枚**、payload 里放**批次号**
（不再放单条单号）⇒ **逐条追溯**不能再靠 `print_logs` 一行完成（一次打印 = 一行）。

故拆成三层：
  - `print_batches`        一次打印动作（批次号 = payload 里那一个 token）；
  - `print_batch_records`  本次包含哪些单号（`seq` 从 1 起 = 前端**勾选顺序**，与模板「第 k 组」一一对应）；
  - `print_logs` 新增两列    `batch_no`（按批次反查）+ `record_count`（这一行代表几条，审计页据此显示）。

⚠️ 幂等：全部 `IF NOT EXISTS`（历史库可能已由 `app/database.py::init_db` 的 `create_all` 先建过）。
⚠️ **命名必须与 SQLAlchemy 默认一致**（否则被对象差分守卫抓出）：
   PK = `<表名>_pkey`；FK 两侧都必须叫 `fk_print_batch_records_batch_id`；
   单列 UNIQUE 由 PG 命名为 `print_batches_batch_no_key`（与模型 `unique=True` 的 create_all 产物同名）。
⚠️ 两张新表**都是 append-only**：不设 `updated_at` ⇒ **不要**加进 `app/database.py::_AUDIT_UPDATED_AT_TABLES`
   （与 `print_logs` 同族，理由见该清单处的注释）。
⚠️ `print_logs.record_count` 用 `NOT NULL DEFAULT 1`：存量行（一次打印一条）语义正好是 1，无需回填。
"""
from alembic import op

revision = "e3f4a5b6c7d8"
down_revision = "d1e2f3a4b5c6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS print_batches (
            id SERIAL PRIMARY KEY,
            batch_no VARCHAR(40) NOT NULL UNIQUE,
            contract_type VARCHAR(10) NOT NULL,
            contract_id INTEGER NOT NULL,
            print_content VARCHAR(40) NOT NULL,
            template_id INTEGER,
            record_count INTEGER NOT NULL DEFAULT 0,
            created_by INTEGER,
            created_at TIMESTAMPTZ NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS print_batch_records (
            id SERIAL PRIMARY KEY,
            batch_id INTEGER NOT NULL,
            seq INTEGER NOT NULL DEFAULT 0,
            record_no VARCHAR(80),
            CONSTRAINT fk_print_batch_records_batch_id
                FOREIGN KEY (batch_id) REFERENCES print_batches (id) ON DELETE CASCADE
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_print_batches_contract ON print_batches (contract_type, contract_id)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_print_batches_created_by ON print_batches (created_by)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_print_batch_records_batch ON print_batch_records (batch_id)")
    # print_logs 扩两列：既有行为（一次打印一行、一条记录）逐字不变
    op.execute("ALTER TABLE print_logs ADD COLUMN IF NOT EXISTS batch_no VARCHAR(40)")
    op.execute("ALTER TABLE print_logs ADD COLUMN IF NOT EXISTS record_count INTEGER NOT NULL DEFAULT 1")
    op.execute("CREATE INDEX IF NOT EXISTS ix_print_logs_batch_no ON print_logs (batch_no)")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_print_logs_batch_no")
    op.execute("ALTER TABLE print_logs DROP COLUMN IF EXISTS record_count")
    op.execute("ALTER TABLE print_logs DROP COLUMN IF EXISTS batch_no")
    op.execute("DROP TABLE IF EXISTS print_batch_records")
    op.execute("DROP TABLE IF EXISTS print_batches")
