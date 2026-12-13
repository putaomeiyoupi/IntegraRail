"""0062 内置管理员补齐目录权限码（口径 A：admin = 目录全量；`R-0145`，2026-09-25 用户拍板）

背景（为什么要这条迁移）
----------------------
`mcp:plaintext` 由 `0053`（2026-09-18）引入，但那次**只加了用户级开关列与权限码，没写回填迁移**
⇒ 存量库的 `admin` 至今缺这个码（本机实测 20/21）。而三条路把「人工补上」全堵死了：

1. ``DEFAULT_USER_PERMISSIONS["admin"] = list(PERMISSIONS.keys())`` 只在**新建**账号时生效；
2. ``app/seed.py`` 对**已存在**账号「只补空权限、绝不覆盖」（刻意，避免抹掉手工调整过的集合）；
3. ``PATCH /users/{id}`` 对 admin **整体 400**（「系统内置、不可编辑」，防自我降权）。

后果全是**静默**的：① 用户管理「权限」页那一项恒为灰的未勾选状态（使用者只能读成「没这权限」）；
② ``app/mcp/auth.py::plaintext_allowed`` 要求「**有码** AND 开关开」⇒ 给 admin 自己的 MCP 令牌
开明文**恒 400**；③ 新库 seed 出来的 admin 却是 21 项 ⇒ **同一份代码两种行为且不报任何错**。

口径（用户 2026-09-25 拍板 A）
----------------------------
**admin 持有全部目录码**，管理界面上应显示为**已勾选**。安全性不因此下降：读明文还要过第二道
``users.mcp_allow_plaintext``（默认 false）—— 单有权限码仍读不到明文。这正是「能力」与「状态」
分离的本来用意（见 ``app/mcp/auth.py`` 的双重判定说明）。

实现要点
--------
- **幂等**：以 ``NOT (permissions @> 全量快照)`` 作前置 ⇒ 已齐的库**零行更新**、可安全重放；
- **非破坏**：用「现有 ∪ 全量」而不是「直接置为全量」⇒ 不会抹掉该行上任何既有码
  （含历史遗留的未知码，它们本就无序，留着比删掉安全）；
- **规范化**：并集后 `DISTINCT + ORDER BY`，与 ``normalize_permissions`` 的
  ``jsonb_agg(DISTINCT x ORDER BY x)`` **同口径** ⇒ 「迁移来的」与「API 改过的」数组顺序可比，
  不会出现「同一份权限、两种排序」的假差异；
- ⚠️ **语义冻结**：码表**内联快照**，**不** import ``app.permissions`` —— 迁移已发布即为历史，
  后续目录增删不得回头改变本迁移的行为（与 `0045` 的权限码白名单同一纪律）；
- **自检**：补完仍缺码 ⇒ ``raise``（alembic 事务整体回滚）⇒ 不会出现「跑完了但没修好」。

downgrade：**刻意 no-op**
反向只会把库推回那个「界面上点不动、能力静默失效」的状态；且用户可能已手工调整过该行。
这里只保证「链可回退 + upgrade 可重放」，与 `0046` 的取证口径一致。
⚠️ 另注：全新库 seed 出来的 admin 本就是全量 ⇒ 本迁移在那类库上是**零副作用 no-op**。
"""
import sqlalchemy as sa
from alembic import op

revision: str = "d1a2b3c4e5f6"
down_revision: str = "4640e2f5371c"
branch_labels = None
depends_on = None


_ADMIN_USERNAME = "admin"

# 2026-09-25 的目录全量快照（21 码，逐字对齐 app/permissions.py::_CATALOG，顺序亦一致）。
# ⚠️ 内联是**有意**的，见 docstring「语义冻结」。
_FULL_CATALOG: tuple[str, ...] = (
    "module:contract",
    "module:library",
    "module:commissioning",
    "dashboard:view",
    "supply:read",
    "supply:write",
    "purchase:read",
    "purchase:write",
    "logistics:write",
    "match:write",
    "party:read",
    "party:write",
    "user:manage",
    "print_template_edit",
    "settings:manage",
    "mcp:plaintext",
    "library:read",
    "library:write",
    "commissioning:read",
    "commissioning:write",
    "commissioning:report",
)

_CODES_JSON = "[" + ", ".join(f'"{c}"' for c in _FULL_CATALOG) + "]"

# 一条语句完成「补齐 + 去重 + 字典序规范化」；WHERE 前置保证幂等（已齐则零行更新）。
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
            "[0062] 自检失败：内置管理员仍未包含目录全量快照中的某些码 —— 迁移已整体回滚。"
            "常见原因：users.username 不是 'admin'，或 users.permissions 不是合法 JSONB 数组。"
        )


def downgrade() -> None:
    """刻意 no-op：见模块 docstring（反向会把库推回「点不动 + 能力静默失效」的状态）。"""
