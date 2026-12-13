"""0089 调试记录号改按设备独立编号（CR 模板加 {CONTRACT} 槽）

背景
----
使用者 2026-10-20（R-0209）就调试记录弹窗（QSH-2 实机截图）指出：调试记录编号
CR-006/005/004 是**全库拉通计数**，要求**每台设备单独编号**。

取号引擎（numbering_alloc.allocate_no）的 scope = 「当前模板渲染出的静态段」
⇒ 让 CR 的出厂格式含 {CONTRACT} 槽、调用点传**设备编号**，即得按设备独立计数：
静态段 = CR-<设备编号>-，扫描已用号与行锁都按它分组 ⇒ 每台设备各自从 001 起算
（如 CR-QSH-2-001）。CR 早在 numbering.py 即注册为 sub_doc（{CONTRACT} 合法），
本次只是把出厂格式从 {PREFIX}-{SEQ:3} 改为 {PREFIX}-{CONTRACT}-{SEQ:3}。

本迁移做什么
-----------
把 numbering_templates 的 CR 行格式更新为新出厂格式。

⚠️ **只改仍是出厂默认格式的行**（WHERE format = 旧默认）：管理员已自定义过 CR
格式的库不动 —— 尊重配置意图；那种库保持原格式，调用点传的 contract_no 对不含
{CONTRACT} 槽的格式无副作用（render 时忽略），只是编号仍按原格式计。

幂等性
-------
UPDATE 带 format 条件：复跑时行已是新格式 ⇒ 0 行受影响，no-op。

存量记录不改写
------------
历史 CR-001 形式**原样保留**（append-only 纪律）：新旧格式按字面前缀天然共存 —
旧号 CR-001 不匹配新静态段 CR-<设备编号>-；新号 CR-QSH-2-001 的剩余段
「QSH-2-001」非纯数字，也不会被旧静态段 CR- 的扫描误纳入 ⇒ 互不撞号，
uq_cr_record_no 唯一约束安全。

与 init_db / TEMPLATE_DEFS 的双真源
-----------------------------------
app/numbering.py::TEMPLATE_DEFS 的 CR 出厂格式、app/database.py 的预置 INSERT
同步改为新格式：新库两条建库路径直接落地新格式，存量库靠本迁移对齐。
一致性由 tests/api/test_alembic_migration.py（种子数据 diff）+ 
tests/api/test_numbering_templates_api.py（EXPECTED_ORDER）钉住。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f8fc16181c11"  # 0089
down_revision: Union[str, None] = "cda274657b22"  # 0088 stage_state_reopen_from
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# CR=调试记录号。旧出厂默认（0025 起 12 行 + 0044 补 CR 行 + init_db 预置同值）；
# 新默认含 {CONTRACT} 槽 = 设备编号（R-0209 每台设备独立编号）。
_CR_OLD_DEFAULT = "{PREFIX}-{SEQ:3}"
_CR_NEW_DEFAULT = "{PREFIX}-{CONTRACT}-{SEQ:3}"


def upgrade() -> None:
    # updated_at 显式置 now()：有 set_updated_at 触发器时会被触发器同值覆盖（无害），
    # 无触发器时也不留陈旧时间戳。
    op.execute(
        sa.text(
            "UPDATE numbering_templates SET format = :new, updated_at = now() "
            "WHERE template_key = 'CR' AND format = :old"
        ).bindparams(new=_CR_NEW_DEFAULT, old=_CR_OLD_DEFAULT)
    )


def downgrade() -> None:
    # 只回退**模板格式**；已按设备段生成的实际记录号不改写（数据不可逆部分留库）。
    op.execute(
        sa.text(
            "UPDATE numbering_templates SET format = :old, updated_at = now() "
            "WHERE template_key = 'CR' AND format = :new"
        ).bindparams(old=_CR_OLD_DEFAULT, new=_CR_NEW_DEFAULT)
    )
