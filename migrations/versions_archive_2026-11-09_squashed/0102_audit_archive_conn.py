"""0102 审计冷库：连接形态（同实例/独立实例）+ 地址账号密码 + 变更校验闸门

背景（2026-10-30 用户第二轮反馈，`R-0240` 追加）
------------------------------------------------
1. 冷库**不一定同实例**，可能在别的机器 ⇒ 需要 `cold_mode`（same_instance / remote）
   与 `cold_host` / `cold_port` / `cold_user` / `cold_password_enc`；
2. 用户要求「冷库地址的设置也放 UI」⇒ 密码必须能落库，但**不能明文**
   （`audit_archive_config` 整行会被审计触发器快照进 `change_log`，明文等于写两份表）
   ⇒ 存 Fernet 密文，密钥由 `JWT_SECRET` 派生（`app/secret_box.py`）；
3. 语义收紧为三条不变式（此前只写了"地址不可改"，实际只冻结库名、地址却有 env 后门，
   文档与实现不一致）：
   - **启用不可撤销**（不变）；
   - **冷库库名冻结**（台账的坐标基准）；
   - **连接地址可改**（迁移/恢复必需）⇒ 改完写 `conn_changed_at`，
     `verified_at < conn_changed_at` 期间**拒绝继续归档**（必须先「校验冷库」）。

⚠️ 迁移不可变性：本迁移只**新增列** + `CREATE OR REPLACE` 守卫函数（仅把报错文案从
   "冷库地址不可修改"改成"冷库库名不可修改"，**行为不变**：仍禁清空 `enabled_at`、
   禁改 `cold_db_name`、禁删行）。不改 `0100` / `0101` 的任何字节。

⚠️ 与 `init_db` 双真源：列由 `database.py` 的补列清单同步；守卫复用
   `app.audit_archive.config_guard_sqls()`；CHECK 约束名与模型 `__table_args__` 逐字一致。
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from app.audit_archive import config_guard_sqls

revision: str = "f2c9d7a6b153"  # 0102
down_revision: Union[str, None] = "d8f2b5c0e473"  # 0101 audit_archive_auto
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    # ① 冷库形态：同实例（只填库名）/ 独立实例（填地址与账号）
    op.add_column(
        "audit_archive_config",
        sa.Column("cold_mode", sa.String(16), nullable=False, server_default=sa.text("'same_instance'")),
    )
    op.add_column("audit_archive_config", sa.Column("cold_host", sa.String(255), nullable=True))
    op.add_column("audit_archive_config", sa.Column("cold_port", sa.Integer(), nullable=True))
    op.add_column("audit_archive_config", sa.Column("cold_user", sa.String(63), nullable=True))
    # ② 密码密文（Fernet；永不回传前端，只回 password_set / password_readable）
    op.add_column("audit_archive_config", sa.Column("cold_password_enc", sa.Text(), nullable=True))
    # ③ 变更 ↔ 校验闸门
    op.add_column(
        "audit_archive_config",
        sa.Column("conn_changed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "audit_archive_config",
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_check_constraint(
        "ck_audit_archive_cold_mode",
        "audit_archive_config",
        "cold_mode IN ('same_instance', 'remote')",
    )

    # ④ 守卫函数文案准确化（行为不变；幂等 CREATE OR REPLACE）
    for sql in config_guard_sqls():
        op.execute(sql)


def downgrade() -> None:
    op.drop_constraint("ck_audit_archive_cold_mode", "audit_archive_config", type_="check")
    for col in (
        "verified_at",
        "conn_changed_at",
        "cold_password_enc",
        "cold_user",
        "cold_port",
        "cold_host",
        "cold_mode",
    ):
        op.drop_column("audit_archive_config", col)
    # 守卫函数保持 upgrade 后的版本：与 0100 的差异**仅是报错文案**，行为逐条一致
    # （禁清空 enabled_at / 禁改 cold_db_name / 禁删行），故不反向替换，避免制造
    # "同一函数两套实现"的维护分叉。
