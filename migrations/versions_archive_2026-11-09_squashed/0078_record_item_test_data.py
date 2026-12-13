# -*- coding: utf-8 -*-
"""0078 commissioning_record_items 加 test_data（测试数据落调试端，2026-10-10）

为什么
------
使用者 2026-10-10 指正：**「测试数据」不属于模板，应在「提交调试」时逐项填写**。

原设计（`2026-10-10` 白天那次五要素）把「③ 测试数据」放在**模板 items** 里，
但它录的是**本次实测的具体数值**（如「电压 220V±10%，实测 218V，持续 30 分钟」）——
每次调试读数都可能不同，放在模板里等于给了一个**假的历史事实**（看起来像"当时测的"，
实际是"计划测什么"）。这与「调试记录 = 历史事实，append-only」的既有纪律冲突。

⚠️ 这是**第二个「配置 vs 运行时」放错位**的问题
（第一个是同日订正的「通过/不通过判断」—— 那是结论，本就该在调试端判定）。
判据：**凡「每次运行都不同」的量，一律属调试端，不属模板。**

改动范围
--------
- 本迁移：明细表加可空列 `test_data TEXT`（存量明细为 NULL = 「未记录实测值」）。
- 模板 `items` 的 `test_data` 字段**保留在库**但前端不再录入（不做删除）——
  ⚠️ 理由同 0075 删 `records.install_location` 的反面：存量 JSONB 里可能有值，
  直接删列会让**存量模板读不出来**（Pydantic 缺键）。改 schema 为「不再写入 + 读侧忽略」。
  ⇒ 判据：`DeviceRead`/`TemplateItemDef` 仍接受该键（向后兼容），但前端不再产出。

⚠️ **幂等**：`ADD COLUMN IF NOT EXISTS`。
"""
from alembic import op

revision: str = "a1b2c3d4e5fb"
down_revision: str = "a1b2c3d4e5fa"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 🔴 Text 而非 String(200)：实测数据常需记单位与量程（如「220V±10%，持续 30 分钟，3 次」）
    op.execute("ALTER TABLE commissioning_record_items ADD COLUMN IF NOT EXISTS test_data TEXT")


def downgrade() -> None:
    # ⚠️ 列可删，但**实测值会丢失**（不可逆操作的正常代价）
    op.execute("ALTER TABLE commissioning_record_items DROP COLUMN IF EXISTS test_data")
