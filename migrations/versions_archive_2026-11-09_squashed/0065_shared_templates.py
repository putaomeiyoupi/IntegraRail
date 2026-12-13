# -*- coding: utf-8 -*-
"""调试模板共享库：加 is_shared + category_id 可空 + 换两条部分唯一索引（v2.6，`R-0151`）

Revision ID: d1e2f3a4b5c6
Revises: b4c5d6e7f8a9
Create Date: 2026-09-27

背景（v2.6 增量块，见 `docs/system_design_commissioning.md`）
----------------------------------------------------------
`commissioning_templates` 是本板块唯一的「项目内」模板（挂 `commissioning_categories` 叶子、
经 `project_id` 归属某项目）。使用者要求把某些模板**跨项目共享** ⇒ 引入「共享模板库」：

- 池内模板 `is_shared = true` 且 `category_id IS NULL`（不挂任何项目分类）；
- **只作「来源」，必须先复制到项目分类叶子才能用** —— 设备定位由 `project_node_id` +
  `category_id` 两个**必填**字段决定，池内模板不属任何项目 ⇒「设备该挂哪」定不了。

⚠️ 为什么唯一约束**必须重做**（本迁移最容易漏的一步）
----------------------------------------------------
原约束 = `UNIQUE(category_id, name)`。而 PG 里 **NULL 不参与唯一比较** ⇒ 只把 `category_id`
放宽为可空、**不动约束**的话，池内可以建出**任意多个同名模板**（约束形同虚设）。
故拆成两条**部分唯一索引**：
  - 项目内：`UNIQUE(category_id, name) WHERE is_shared = false`（语义与原来完全一致）
  - 池内  ：`UNIQUE(name) WHERE is_shared = true`（池内全局唯一）

⚠️ 幂等：全部 `IF NOT EXISTS` / `IF EXISTS`（历史库可能已由 `app/database.py` 的自愈段先做过）。
⚠️ **DDL 双真源**：本迁移与 `app/database.py::init_db` 的模板自愈段**必须成对**（理由与 0063 同）。
⚠️ `downgrade` 前置：`category_id` 要加回 NOT NULL，故**必须先确认没有池内模板**。
   本迁移检测到 `is_shared = true` 的行时**直接报错拒绝回滚**，而不是静默删掉它们 ——
   删用户模板是不可接受的副作用。
"""
import sqlalchemy as sa
from alembic import op

revision = "d1e2f3a4b5c6"
down_revision = "b4c5d6e7f8a9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # ① 新增 is_shared：NOT NULL + DEFAULT false ⇒ 存量（项目内）模板自动落 false，无需回填。
    op.execute(
        "ALTER TABLE commissioning_templates "
        "ADD COLUMN IF NOT EXISTS is_shared BOOLEAN NOT NULL DEFAULT false"
    )
    # ② category_id 放宽为可空（池内模板不挂任何分类）。对已可空的列是 no-op，幂等。
    op.execute("ALTER TABLE commissioning_templates ALTER COLUMN category_id DROP NOT NULL")
    # ③ 换唯一约束：旧的整体约束 → 两条部分唯一索引。
    #    ⚠️ DROP CONSTRAINT 与 DROP INDEX 都写：UniqueConstraint 在 PG 里表现为约束（自带同名索引），
    #       但若历史库里曾被建成纯索引，只 DROP CONSTRAINT 会漏 ⇒ 两条都执行（幂等、无副作用）。
    op.execute("ALTER TABLE commissioning_templates DROP CONSTRAINT IF EXISTS uq_ct_cat_name")
    op.execute("DROP INDEX IF EXISTS uq_ct_cat_name")
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_ct_cat_name ON commissioning_templates "
        "(category_id, name) WHERE is_shared = false"
    )
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_ct_shared_name ON commissioning_templates "
        "(name) WHERE is_shared = true"
    )


def downgrade() -> None:
    bind = op.get_bind()
    left = bind.execute(
        sa.text("SELECT count(*) FROM commissioning_templates WHERE is_shared")
    ).scalar()
    if left:
        raise RuntimeError(
            f"拒绝回滚：仍有 {left} 条共享模板（is_shared = true）。"
            "category_id 要加回 NOT NULL，必须先把它们处理掉"
            "（复制到某个项目的分类叶子后删除，或人工改成项目内模板）。"
            "本迁移刻意不自动删除用户数据。"
        )
    op.execute("DROP INDEX IF EXISTS uq_ct_shared_name")
    op.execute("DROP INDEX IF EXISTS uq_ct_cat_name")
    op.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS uq_ct_cat_name ON commissioning_templates "
        "(category_id, name)"
    )
    op.execute("ALTER TABLE commissioning_templates ALTER COLUMN category_id SET NOT NULL")
    op.execute("ALTER TABLE commissioning_templates DROP COLUMN IF EXISTS is_shared")
