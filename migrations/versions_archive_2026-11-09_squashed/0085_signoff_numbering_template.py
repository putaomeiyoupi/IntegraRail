"""0085 签收单号模板行（numbering_templates 补 PS）

背景
----
2026-10-17 采购合同新增「签收」功能（镜像供货「移交」），签收单号由后端按 PS 模板
自动分配。``app/numbering.py::TEMPLATE_DEFS`` 已注册 ``PS``（第 14 类），但
``numbering_templates`` 表里缺这一行 ⇒ 设置页看不到签收单号规则、管理员无法调整。

本迁移做什么
-----------
向 ``numbering_templates`` 补插 ``PS``（签收单号）一行，格式与 TR 一致
（``{PREFIX}-{SEQ:3}``）。CR（0044）同款先例：模板行是**配置数据**，缺了不报错
（``get_format`` 缺行回退默认格式）但功能不可见——属静默缺口，故补迁移。

幂等性
-------
``ON CONFLICT (template_key) DO NOTHING``：生产库若已被 init_db 预置（含 PS 的
新版）则本迁移为 no-op；两条建库路径产出同一份 14 行配置。

与 `init_db` 的双真源
--------------------
``app/database.py`` 的预置 ``INSERT`` 同步加 PS 行（同文件 _AUDIT_UPDATED_AT_TABLES
早已含 numbering_templates ⇒ updated_at 触发器两条路径都有）。
一致性由 ``tests/api/test_alembic_migration.py``（种子数据 diff + 完整性断言）钉住。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c1d2e3f4a5b7"  # 0085
down_revision: Union[str, None] = "f7a8b9c0d1e2"  # 0084 采购签收表
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# PS=签收单号（第 14 行）。前 13 行由 0025（12 行）+ 0044（CR）插入，此处只补这一行。
_PS_ROW = ("PS", "签收单号", "PS", "{PREFIX}-{SEQ:3}")


def upgrade() -> None:
    op.execute(
        sa.text(
            "INSERT INTO numbering_templates (template_key, label, prefix, format) "
            "VALUES (:k, :label, :prefix, :fmt) "
            "ON CONFLICT (template_key) DO NOTHING"
        ).bindparams(k=_PS_ROW[0], label=_PS_ROW[1], prefix=_PS_ROW[2], fmt=_PS_ROW[3])
    )


def downgrade() -> None:
    # 与 0044 同款声明：downgrade 不是数据恢复路径；只删出厂默认行。
    # ⚠️ 不校验 format 是否被管理员改过——若已改过，删掉的也不是原格式了，
    #    这与 CR 行的既有取舍一致（配置行删了可由 init_db/迁移重建）。
    op.execute(
        sa.text("DELETE FROM numbering_templates WHERE template_key = :k").bindparams(
            k=_PS_ROW[0]
        )
    )
