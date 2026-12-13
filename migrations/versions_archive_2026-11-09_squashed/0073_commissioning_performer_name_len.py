# -*- coding: utf-8 -*-
"""0073 commissioning_records.performer_name 放宽到 200（配合调试单位/人员，2026-10-09）

需求（2026-10-09）
------------------
提交调试弹窗去掉「调试人（内部账号）」下拉，「或外协单位/姓名」改名
**「配合调试单位/人员」**，且**多个单位/人员用 ``/`` 分隔**。
⇒ 原 ``VARCHAR(100)``（按「一个单位或一个姓名」设计）装不下
「甲方单位/乙方单位/监理单位/张三/李四」这类多值串 ⇒ **加宽到 200**。

⚠️ 只加宽、**不重命名也不改语义**：列名/含义不变（旧行是「外协单位/姓名」，
新行是「配合调试单位/人员」，同一条自由文本列，读侧 `performer_display` 统一呈现）。

⚠️ **幂等**：`ALTER ... TYPE VARCHAR(200)` 重复执行结果一致（无数据变更，PostgreSQL
在长度**变大**时只改元数据，不重写整表）。
⚠️ **DDL 双真源**：alembic = schema 唯一真源（单跑即完整）；`init_db` 只做**历史库自愈**，
对 alembic 库 no-op ⇒ 本条**不需要**在 `app/database.py` 加并行 ALTER
（自愈段只处理「缺列/缺约束」，列宽不是缺列）。

⚠️ `downgrade` 收窄回 100 时，若已有超 100 字符的行 ⇒ PostgreSQL **直接报错**（不截断）。
这是有意为之：静默截断会把「配合单位名单」砍掉后半截，是**数据损坏**而非修复。
"""
from alembic import op

revision: str = "f1c2d3e4a5b6"
down_revision: str = "e7a9b2c4d6e8"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE commissioning_records "
               "ALTER COLUMN performer_name TYPE VARCHAR(200)")


def downgrade() -> None:
    # ⚠️ 存在 >100 字符的行时本语句会失败（有意：宁可失败也不静默截断名单）。
    op.execute("ALTER TABLE commissioning_records "
               "ALTER COLUMN performer_name TYPE VARCHAR(100)")