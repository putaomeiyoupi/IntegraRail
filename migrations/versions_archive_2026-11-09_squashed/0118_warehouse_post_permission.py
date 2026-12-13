"""0118 新增 `warehouse:post`（仓库单据过账）并回填内置管理员（`R-0261`，2026-11-08）

背景（为什么要这条迁移）
----------------------
`POST /warehouse/inbound/{id}/post` 与 `/outbound/{id}/post` 的闸门此前是
``warehouse:write`` —— 与「建单 / 改草稿」同一个码。结果是持有 write 的人可以
**自己制单、自己过账**，中间没有第二人复核；而盘点调账早已单列 ``warehouse:adjust``，
口径不一致。仓库内控通常要求**制单与过账分离**。

本次新增 ``warehouse:post``：草稿 → 库存变动必须另有该码；``warehouse:write`` 退回
「建单 / 改草稿」的本义。

为什么必须有**回填迁移**（而不是只改代码）
----------------------------------------
权限码只加进 ``_CATALOG`` 而不动数据，会形成**静默漂移**：

1. ``DEFAULT_USER_PERMISSIONS["admin"] = list(PERMISSIONS.keys())`` 只在**新建**账号时生效；
2. ``app/seed.py`` 对已存在账号「只补空权限、绝不覆盖」；
3. ``PATCH /users/{id}`` 对 admin **整体 400**（系统内置、不可编辑）。

⇒ 存量库里 admin **永远补不上**这个码，而新库 seed 的 admin 有 ⇒ 同一份代码两种行为。
先例：``0053``（mcp:plaintext）漏了回填，实测 dev 库 admin 20/21、开明文恒 400；
口径见 ``0062`` 与 ``TOPICS_contracts.md`` 同步点 ⑥。

实现要点
--------
- **幂等**：``WHERE NOT (permissions @> 快照)`` 作前置 ⇒ 已含该码的库零行更新，可安全重放；
- **非破坏**：用「现有 ∪ 快照」，不覆盖该行任何既有码；
- **规范化**：并集后 ``DISTINCT + ORDER BY``，与 ``normalize_permissions`` 同口径；
- ⚠️ **语义冻结**：码表内联快照，**不** import ``app.permissions``（迁移已发布即为历史）；
- **自检**：补完仍缺码 ⇒ raise（整事务回滚），不会出现「跑完了但没修好」；
- 只为**内置 admin** 回填。其余账号按业务需要由管理员在界面上授予 —— 过账是新增权力，
  不该顺手发给任何存量账号。

downgrade：**刻意 no-op**。反向删除权限码只会把库推回「制单即过账」的不受控状态；
且管理员可能已按新口径调整过该行。与 ``0062`` 的取证口径一致。
"""
import sqlalchemy as sa
from alembic import op

revision: str = "d5b8c2a71f04"
down_revision: str = "c8d1e4f7b0a3"
branch_labels = None
depends_on = None


_ADMIN_USERNAME = "admin"

# 2026-11-08 的新增码快照（**只有本码**：本条迁移的语义就是「补这一个」）。
_NEW_CODES: tuple[str, ...] = ("warehouse:post",)

_CODES_JSON = "[" + ", ".join(f'"{c}"' for c in _NEW_CODES) + "]"

# 一条语句完成「补齐 + 去重 + 字典序规范化」；WHERE 前置保证幂等。
_BACKFILL = sa.text(
    f"""
    UPDATE users
       SET permissions = COALESCE((
             SELECT jsonb_agg(DISTINCT elem ORDER BY elem)
               FROM (
                     SELECT jsonb_array_elements_text(
                                COALESCE(users.permissions, '[]'::jsonb)) AS elem
                     UNION
                     SELECT jsonb_array_elements_text('{_CODES_JSON}'::jsonb)
                    ) AS merged
           ), '[]'::jsonb)
     WHERE username = '{_ADMIN_USERNAME}'
       AND NOT (COALESCE(permissions, '[]'::jsonb) @> '{_CODES_JSON}'::jsonb)
    """
)

# 自检：该行必须已包含快照全部码（拿快照本身当判据，不读应用模块）
_COUNT_MISSING = sa.text(
    f"""
    SELECT COUNT(*)
      FROM users
     WHERE username = '{_ADMIN_USERNAME}'
       AND NOT (COALESCE(permissions, '[]'::jsonb) @> '{_CODES_JSON}'::jsonb)
    """
)


def upgrade() -> None:
    bind = op.get_bind()
    bind.execute(_BACKFILL)

    missing = bind.execute(_COUNT_MISSING).scalar_one()
    if missing:
        raise RuntimeError(
            "[0118] 自检失败：内置管理员仍未包含 warehouse:post —— 迁移已整体回滚。"
            "常见原因：users.username 不是 'admin'，或 users.permissions 不是合法 JSONB 数组。"
        )


def downgrade() -> None:
    """刻意 no-op：见模块 docstring（反向会把库推回「制单即过账」的不受控状态）。"""
