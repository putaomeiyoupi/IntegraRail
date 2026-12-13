# -*- coding: utf-8 -*-
"""0076 devices 作废位：is_void / void_reason / voided_at（2026-10-10）

为什么加
--------
调试台账需要第三种「在册状态」：**在册（启用/停用）** 与 **已作废**。

🔴 **「作废」与「停用」是两个正交维度，不是三态一列**
---------------------------------------------------------------
| 维度 | 取值 | 含义 |
|---|---|---|
| `status`（既有） | pending / passed / failed | **调试进度**（待调试 / 完成 / 未通过） |
| `is_active`（既有，`R-0158`） | true / false | **停用位**：冻结一切「新用途」（不再接受调试提交），历史照常可见 |
| `is_void`（本迁移） | true / false | **作废位**：从台账划掉，不参与任何统计口径；**历史记录一行不动** |

⚠️ **为什么必须独立一位、不能塞进 `is_active`**：`is_active` 已被 `R-0158` 固化为
「冻结一切新用途」，且被**模板 / 阶段 / 设备**三处共用；把「作废」塞进去会让一个布尔位
承担两种语义（停用但应计入统计 vs 作废不该计入），判断点反而更多、更乱。

🔴 **不变式（业务层守）：`is_void = true ⇒ is_active = false`**
---------------------------------------------------------------
「停用」的前提是**设备还在册、只是暂时不用**；作废是**从册子上划掉**
⇒ 一台不存在的设备谈不上「启用」或「停用」⇒ 作废后启停是**概念冗余**。
⇒ 「作废 ⇒ 强制停用」，且**作废后「启用」是不可达状态**。
⚠️ 这条不变式**由业务层（`void_device`）保证**，不建 DB CheckConstraint：
   约束会把「先作废、再手工改 is_active」的直调写变成 500 报错，
   而业务层拦 + 返回 400 更能给出可读理由。读侧一律按 `is_void` 优先判定。

🔴 **「恢复在册」≠「恢复启用」**
---------------------------------------------------------------
恢复后回到**停用**，需人**再明确点一次启用**才回到工作序列。
⚠️ 刻意**不做「精确还原作废前的状态」**：作废期间项目情况可能已变
（这台设备常正是因为方案推翻才作废的），自动回到「启用」会让一台刚恢复的设备
**立刻计入「本阶段需调试 N 台」而无人注意** ⇒ 多一次点击换一个「不静默的状态变化」。

⚠️ **物理删除带记录的设备仍然禁止**（`records.device_id` 是 `ON DELETE CASCADE`，
   删设备会**静默销毁**记录 + 逐项明细 + 阶段状态）⇒ **作废是它唯一的替代出口**，
   这也是本迁移存在的意义。

数据影响：**纯加列，不动任何存量数据** ⇒ 存量设备一律 `is_void=false`（在册），
列表与统计的现有行为**完全不变**（排除作废/停用的口径是后端新加的可选参数）。

⚠️ **幂等**：全部 `ADD COLUMN IF NOT EXISTS` / `CREATE INDEX IF NOT EXISTS`。
⚠️ **DDL 双真源**：alembic = schema 唯一真源；`init_db` **不**加并行 ALTER
   （加列不属于「缺列/缺约束」自愈范畴的常见场景 —— 它对 alembic 库是 no-op，
   而历史库由本迁移负责；双写会引入漂移）。
"""
from alembic import op

revision: str = "a1b2c3d4e5f8"
down_revision: str = "f6a7b8c9d0e1"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 作废位：NOT NULL + 默认 false ⇒ 存量行自动为「在册」，无需回填
    op.execute("ALTER TABLE devices ADD COLUMN IF NOT EXISTS "
               "is_void BOOLEAN NOT NULL DEFAULT false")
    # 作废原因 / 时间：可空（未作废时无意义）
    # ⚠️ Text 而非 String(200)：作废原因常需一句话交代背景（方案推翻 / 重复建档 / 已拆除）
    op.execute("ALTER TABLE devices ADD COLUMN IF NOT EXISTS void_reason TEXT")
    op.execute("ALTER TABLE devices ADD COLUMN IF NOT EXISTS "
               "voided_at TIMESTAMP WITH TIME ZONE")
    # 索引：列表与统计默认按 `NOT is_void` 过滤 ⇒ 建部分索引
    # ⚠️ 部分索引（WHERE is_void = false）比全列索引小得多 —— 绝大多数行都在册
    op.execute("CREATE INDEX IF NOT EXISTS ix_devices_not_void ON devices (id) "
               "WHERE is_void = false")


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_devices_not_void")
    op.execute("ALTER TABLE devices DROP COLUMN IF EXISTS voided_at")
    op.execute("ALTER TABLE devices DROP COLUMN IF EXISTS void_reason")
    op.execute("ALTER TABLE devices DROP COLUMN IF EXISTS is_void")
