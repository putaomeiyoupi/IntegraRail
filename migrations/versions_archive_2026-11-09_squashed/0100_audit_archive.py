"""0100 审计冷库归档：配置 + 台账 + 不可逆守卫（P4a-5 / `R-0240`）

设计见 `app/audit_archive.py`。三块：
  ① `audit_archive_config`（单行表 id=1）：`enabled_at` / `cold_db_name` / `hot_days`(90/180/360) /
     `paused_at` / `last_run_at`；CHECK 单行 + CHECK 保留期枚举。
  ② `audit_archive_runs`：每次执行/预演的台账（区间、行数、checksum、状态、操作人）。
  ③ 不可逆守卫 `trg_audit_archive_config_guard`（BEFORE UPDATE OR DELETE）：
     启用后不可清空 `enabled_at`、不可改 `cold_db_name`、不可改启用时刻、整行不可删；
     「取消」的唯一合法形态是 `paused_at` 暂停（可恢复，数据不搬回）。

⚠️ 与 `init_db` 双真源：表由 create_all 建，守卫复用 `app.audit_archive.config_guard_sqls()`。
⚠️ 台账表是「谁把审计搬走了」的唯一证据，**不进** `_EXCLUDED_TABLES`？——相反，它本身
   会被审计覆盖（未排除），搬家动作因此留痕在 `change_log` 里。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.audit_archive import config_guard_sqls

revision: str = "c7e1a4b9d362"  # 0100
down_revision: Union[str, None] = "b5d0f2a8c361"  # 0099 amount_events append-only
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.create_table(
        "audit_archive_config",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=False),
        sa.Column("enabled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cold_db_name", sa.String(63), nullable=True),
        sa.Column("hot_days", sa.Integer(), server_default=sa.text("180"), nullable=False),
        sa.Column("paused_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("updated_by", sa.Integer(), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("id = 1", name="ck_audit_archive_config_singleton"),
        sa.CheckConstraint("hot_days IN (90, 180, 360)", name="ck_audit_archive_hot_days"),
    )

    op.create_table(
        "audit_archive_runs",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cutoff", sa.DateTime(timezone=True), nullable=False),
        sa.Column("range_min", sa.BigInteger(), nullable=True),
        sa.Column("range_max", sa.BigInteger(), nullable=True),
        sa.Column("rows_change_log", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("rows_audit_tx", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column("checksum", sa.String(64), nullable=True),
        # 批次落在哪个库/主机（只记库名与主机，绝不落密码）：运维迁移冷库后，
        # /verify 靠它分清"迁移前/迁移后"的批次
        sa.Column("cold_db_name", sa.String(63), nullable=True),
        sa.Column("cold_host", sa.String(255), nullable=True),
        sa.Column("status", sa.String(16), server_default=sa.text("'running'"), nullable=False),
        sa.Column("dry_run", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("operator_id", sa.Integer(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Index("ix_audit_archive_runs_started_at", "started_at"),
    )

    # 不可逆守卫（函数 + 触发器，幂等）
    for sql in config_guard_sqls():
        op.execute(sql)

    # 审计触发器：新表也要与 0096 的通用审计一致 —— `init_db` 侧由
    # `ensure_audit_triggers` 自动挂，迁移侧必须显式补，否则对象差分测试红（实测）。
    # 两张表都**值得审计**：配置变更（谁启用了分库）与台账新增（谁搬走了数据）。
    for _tbl in ("audit_archive_config", "audit_archive_runs"):
        op.execute(f"DROP TRIGGER IF EXISTS trg_audit_change ON {_tbl}")
        op.execute(
            f"CREATE TRIGGER trg_audit_change AFTER INSERT OR UPDATE OR DELETE ON {_tbl} "
            f"FOR EACH ROW EXECUTE FUNCTION ssr_audit_change()"
        )


def downgrade() -> None:
    op.execute("DROP TRIGGER IF EXISTS trg_audit_archive_config_guard ON audit_archive_config")
    op.execute("DROP FUNCTION IF EXISTS ssr_audit_archive_config_guard()")
    op.drop_table("audit_archive_runs")
    op.drop_table("audit_archive_config")
