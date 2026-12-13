# -*- coding: utf-8 -*-
"""0075 删除 commissioning_records.install_location（位置固定，不属于调试记录，2026-10-09）

为什么删
--------
`install_location` 是**设备属性**（唯一录入处 = 设备台账 `devices.install_location`），
且设备装好后位置**固定不变** ⇒ 把它抄进每轮调试记录，得到的是「每轮重复同一个字符串」的
纯冗余：既占空间、又在记录列表里占一列重复内容，还制造「两处可能不一致」的假象。

⚠️ 这是 0074 的**回退方向修正**：0074（同日早些时候）把它从 `NOT NULL` 改成可空，
是为了让「服务端自动取台账值」这条路径能落库；既然位置固定、快照无价值 ⇒ 直接删列。

⚠️ 数据影响：**删除该列会丢弃历史记录里的位置值**。这是有意的 —— 那些值与
设备台账当前值本就相同（位置固定），删掉**不丢信息**；且需要位置时随时可从设备台账查。
⚠️ **幂等**：`DROP COLUMN IF EXISTS` 重复执行结果一致。
⚠️ **DDL 双真源**：alembic = schema 唯一真源；`init_db` 不需要加并行 ALTER
   （删列不属于「缺列/缺约束」自愈范畴）。

⚠️ ``downgrade`` 会把列加回来但**填不回历史值**（值已丢）—— 这是不可逆操作的正常代价。
"""
from alembic import op

revision: str = "f6a7b8c9d0e1"
down_revision: str = "d3e4f5a6b7c9"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE commissioning_records DROP COLUMN IF EXISTS install_location")


def downgrade() -> None:
    # ⚠️ 列可加回，但**历史值已丢失、填不回**（可空）
    op.execute("ALTER TABLE commissioning_records ADD COLUMN IF NOT EXISTS "
               "install_location VARCHAR(200)")