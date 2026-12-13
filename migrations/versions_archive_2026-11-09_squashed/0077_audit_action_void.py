# -*- coding: utf-8 -*-
"""0077 放宽 commissioning_stage_audit.action 的 CHECK 约束：+ void / unvoid（2026-10-10）

为什么
------
设备作废 / 恢复在册要写审计（`action='void' / 'unvoid'`），但该列有 CHECK 白名单
（`ck_csa_action`）只含 8 个旧值 ⇒ **写入即 500**（`CheckViolationError`，实测踩过：
4 条用例全挂在这一条上）。

⚠️ **这类"往带 CHECK 的枚举列加值"必须配迁移**：ORM 里改 `CheckConstraint` 只改**声明**，
不会改**已有库**的约束 ⇒ 只改模型不改迁移 ⇒ 开发库/生产库行为分叉，且报错发生在**写入时**
（不是启动时）⇒ 极易漏测。

幂等：`DROP CONSTRAINT IF EXISTS` + `ADD CONSTRAINT`（重复执行结果一致）。
⚠️ `ADD CONSTRAINT` **不写 IF NOT EXISTS**（PG 无此语法）⇒ 靠前置 DROP 保证幂等。
⚠️ 新约束**与模型声明逐字一致**（含空格）⇒ 否则对象差分守卫会抓出漂移。
"""
from alembic import op

revision: str = "a1b2c3d4e5fa"
down_revision: str = "a1b2c3d4e5f8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE commissioning_stage_audit DROP CONSTRAINT IF EXISTS ck_csa_action")
    op.execute("ALTER TABLE commissioning_stage_audit ADD CONSTRAINT ck_csa_action "
               "CHECK (action IN ('sort', 'depend', 'create', 'update', 'deactivate', "
               "'skip', 'delete', 'reopen', 'void', 'unvoid'))")


def downgrade() -> None:
    # ⚠️ 回退会**拒绝**已写入的 void/unvoid 行 ⇒ 必须先清它们，否则 ADD CONSTRAINT 失败。
    #    ⚠️ 这是不可逆的审计数据（与「作废要保留历史」同源纪律）：真要回退，先另行导出留存。
    op.execute("DELETE FROM commissioning_stage_audit WHERE action IN ('void', 'unvoid')")
    op.execute("ALTER TABLE commissioning_stage_audit DROP CONSTRAINT IF EXISTS ck_csa_action")
    op.execute("ALTER TABLE commissioning_stage_audit ADD CONSTRAINT ck_csa_action "
               "CHECK (action IN ('sort', 'depend', 'create', 'update', 'deactivate', "
               "'skip', 'delete', 'reopen'))")
