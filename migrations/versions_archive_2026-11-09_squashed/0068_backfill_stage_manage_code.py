"""0068 内置管理员补齐 `commissioning:stage_manage`（口径 A 的续作；`R-0161`，2026-09-29）

背景（为什么必须单开一条迁移）
------------------------------
`commissioning:stage_manage` 由 `0067`（多调试阶段 · 刀 1 · 数据层）引入，但**数据层迁移只管建表**。
`0021_grant_admin_new_codes_on_catalog_growth` / `0024` / `0027` / `0058` 都只回填了**当时的**码集
——`0062` 那一版快照也只到 21 码。而「新增权限码必须同步 6 处」里的第 6 处（幂等回填迁移）
正是为了让**存量库**的 `admin` 拿到新码。

⚠️ 不补会怎样（与 `0062` 同族的静默失效）：
1. ``DEFAULT_USER_PERMISSIONS["admin"]`` = ``_CATALOG`` 全量，**只在新建账号时生效**；
2. ``app/seed.py`` 对已存在账号「只补空权限、绝不覆盖」⇒ 不会补这一码；
3. ``PATCH /users/{id}`` 对 admin **整体 400** ⇒ 使用者**自己补不上**。
⇒ 结果是「新库 admin 有 22 码 / 老库 admin 只有 21 码」的静默漂移：阶段增删改在**老库上
对 admin 直接 403**，且管理界面显示为**未勾选**，使用者只能读成「没这权限」。

实现要点（与 `0062` 逐条同纪律，**刻意复刻**而非抽象共用）
--------------------------------------------------------
- **幂等**：``NOT (permissions @> 全量快照)`` 作前置 ⇒ 已齐的库**零行更新**、可安全重放；
- **非破坏**：取「现有 ∪ 全量」⇒ 不抹掉该行任何既有码（含历史遗留未知码）；
- **规范化**：``DISTINCT + ORDER BY``，与 ``normalize_permissions`` 的
  ``jsonb_agg(DISTINCT x ORDER BY x)`` 同口径 ⇒ 迁移写的与 API 改的可比；
- ⚠️ **语义冻结**：码表**内联快照**，**不** import ``app.permissions`` —— 迁移已发布即历史，
  后续目录增删不得回头改变本迁移行为（`0045` / `0062` 同一纪律）；
- ⚠️ **快照只列到 2026-09-29 为止存在的码**（22 码 = `0062` 那 21 条 + `commissioning:stage_manage`）。
  将来再加码要**新开一条**迁移，**不要**回头改本文件；
- **自检**：补完仍缺码 ⇒ ``raise``（alembic 事务整体回滚）⇒ 不会「跑完了却没修好」。

downgrade：**刻意 no-op**
反向会把库推回「阶段管理点不动」的状态，且该行可能已被手工调整过。只保证「链可回退 +
upgrade 可重放」，与 `0046` / `0062` 取证口径一致。
⚠️ 全新库 seed 出来的 admin 本就是全量 ⇒ 本迁移在那类库上是**零副作用 no-op**。
"""
import sqlalchemy as sa
from alembic import op

revision: str = "b2c3d4e5f6a7"
down_revision: str = "f5a6b7c8d9e0"
branch_labels = None
depends_on = None


_ADMIN_USERNAME = "admin"

# 2026-09-29 的目录全量快照（22 码，逐字对齐 app/permissions.py::_CATALOG，顺序亦一致）。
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
    "commissioning:stage_manage",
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
            "[0068] 自检失败：内置管理员仍未包含目录全量快照中的某些码 —— 迁移已整体回滚。"
            "常见原因：users.username 不是 'admin'，或 users.permissions 不是合法 JSONB 数组。"
        )


def downgrade() -> None:
    """刻意 no-op：见模块 docstring（反向会把库推回「阶段管理点不动」的状态）。"""
