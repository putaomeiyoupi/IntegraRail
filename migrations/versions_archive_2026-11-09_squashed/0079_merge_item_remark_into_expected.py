# -*- coding: utf-8 -*-
"""0079 存量 items 的 remark 并入 expected（模板侧「备注」移除，2026-10-10）

为什么
------
使用者 2026-10-10 三次指正后，模板调试项收敛为**两要素**：① 调试内容 ② 预期效果。
**「备注」也从模板移除**（原话「备注是不是也该在调试端填写」）——
实查存量数据，模板里那栏写的全是「指示灯状态正常」这类**判定标准**，
与 `expected` **语义重复**（两个入口迟早填出不一致的内容）⇒ 归并进 `expected`。

⚠️ 但**不能只是前端不显示** —— 存量 `items` JSONB 里已有 `remark` 键
（设备快照也持有，见下），直接不管就等于**静默丢弃使用者已录的内容**。
⇒ 本迁移把 `expected` 为空、且 `remark` 非空的行，**把 remark 并进 expected**。

⚠️ **设备快照也一起改**：`devices.items` 是生成时从模板复制的**快照**，
其中同样带 `remark` ⇒ 不改则「已生成设备」的调试提交弹窗仍会显示它（口径不一致）。
两处一起改，保持「模板与设备快照同语义」。

判据
----
- 只在 **`expected` 为空** 时才并入（`expected` 有值 ⇒ 它才是权威的预期效果，不覆盖）；
- `remark` 为空 / 空白 ⇒ 不动；
- **`preconditions` 不动**（前置条件仍是「名称 + 备注」两字段，见 `TemplateItemDef` 注释）。

⚠️ **不改则「已生成设备」的调试弹窗口径与新模板不一致** —— 这是必须带上 devices 的原因。
⚠️ **幂等**：合并后 `remark` 键**保留**（不删）⇒ 重复执行不会二次拼接。
   （删掉它反而更干净，但会让「重跑本迁移」变成破坏性操作；保留更安全。）

⚠️ **可逆性**：并入是**复制**而非移动（`remark` 键仍在）⇒ downgrade 只是空转，
不会丢数据 —— 这是刻意的（宁可迁移不完美，也不丢使用者录入的内容）。
"""
from alembic import op

revision: str = "a1b2c3d4e5fc"
down_revision: str = "a1b2c3d4e5fb"
branch_labels = None
depends_on = None


def _merge(tbl: str) -> None:
    """把该表 `items` 数组里 `expected` 空但 `remark` 非空的元素，remark 并进 expected。"""
    # ⚠️ `jsonb_agg(elem || jsonb_build_object(...))`：`||` 右侧**覆盖**左侧同名键
    #    ⇒ 只在 `expected` 为空（COALESCE 兜底）时才写入 `expected`。
    op.execute(f"""
        UPDATE {tbl}
        SET items = (
            SELECT jsonb_agg(
                CASE
                    WHEN COALESCE(elem->>'expected', '') = ''
                         AND COALESCE(elem->>'remark', '') <> ''
                    THEN elem || jsonb_build_object('expected', elem->>'remark')
                    ELSE elem
                END
            )
            FROM jsonb_array_elements(items) AS elem
        )
        WHERE items IS NOT NULL
          AND jsonb_typeof(items) = 'array'
          AND EXISTS (
            SELECT 1 FROM jsonb_array_elements(items) AS e
            WHERE COALESCE(e->>'expected', '') = ''
              AND COALESCE(e->>'remark', '') <> ''
          )
    """)


def upgrade() -> None:
    _merge("commissioning_templates")
    # 设备快照一起改（否则已生成设备的调试弹窗口径与新模板不一致）
    _merge("devices")


def downgrade() -> None:
    # ⚠️ **刻意空转**：并入是「复制」而非「移动」（`remark` 键仍在 JSONB 里）
    #    ⇒ 无法也不应自动撤回（撤回会把已改成「expected」的权威预期效果删掉）。
    #    真要恢复原状：手动把 `expected` 改回 `remark` 的值（数据都在，无丢失风险）。
    pass
