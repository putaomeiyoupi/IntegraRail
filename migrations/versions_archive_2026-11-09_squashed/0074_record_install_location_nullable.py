# -*- coding: utf-8 -*-
"""0074 commissioning_records.install_location 改为可空（位置不再逐轮手填，2026-10-09）

需求（2026-10-09）
------------------
提交调试弹窗**取消「安装位置」输入** —— 位置已经在**设备台账**（``devices.install_location``，
「编辑设备台账」弹窗里那一栏）填过了，而"每个调试阶段都要再写一遍"违背逻辑
（同一台设备在一个项目里位置是**一个**值，不是每轮各填一次）。

做法
----
* 前端去掉输入框；后端 ``create_record`` **自动取** ``devices.install_location`` 落库
  （= 该轮提交瞬间的位置**快照**，设备后来迁址仍能看到"当时在哪"；故**不删列**）。
* 设备台账那一栏留空 ⇒ 本列存 NULL ⇒ 原先的 ``NOT NULL`` 约束会直接**插不进去** ⇒ 本迁移放它。

⚠️ 只改**约束**、不删列、不动数据（存量行的值原样保留）。
⚠️ **幂等**：``DROP NOT NULL IF EXISTS`` —— PG 支持该语法，重复执行结果一致。
⚠️ **DDL 双真源**：alembic = schema唯一真源（单跑即完整）；``init_db`` 只做**历史库自愈**
   （缺列/缺约束），约束放宽不属于自愈范畴 ⇒ **不需要**在 ``app/database.py`` 加并行 ALTER。

⚠️ ``downgrade`` 会失败（除非先把所有 NULL 行填上）—— PostgreSQL 加回 ``NOT NULL`` 遇到
NULL 即报错。这是**有意**：不会静默把 NULL 猜成某个位置。
"""
from alembic import op

revision: str = "d3e4f5a6b7c9"
down_revision: str = "f1c2d3e4a5b6"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE commissioning_records "
               "ALTER COLUMN install_location DROP NOT NULL")


def downgrade() -> None:
    # ⚠️ 存在 NULL 行时本语句会失败（有意：宁可失败，也不把 NULL 猜成某个位置）
    op.execute("ALTER TABLE commissioning_records "
               "ALTER COLUMN install_location SET NOT NULL")