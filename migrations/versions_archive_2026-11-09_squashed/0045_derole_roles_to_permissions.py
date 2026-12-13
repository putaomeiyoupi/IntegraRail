"""0045 去角色化迁移进链：roles / permissions / role_permissions 三表 + users.role_id -> users.permissions

来源：审计 §6.4 **批次 D（DDL 双真源收敛）** 的**第一步实际工作**。
本案原先只存在于 ``app/database.py::_migrate_roles_to_user_permissions``（启动期自愈），
**迁移链里从来没有过**。本迁移把它完整搬进链，使
「``alembic upgrade head``」这一条路径也能把**早年 create_all 建的存量老库**完成去角色化，
而不再依赖启动期兜底。

为什么迁移链里「原本没有」这段
------------------------------
``0001_initial.py:83/85`` 直接就是 ``users.permissions`` JSONB + ``token_version`` ——
即 **0001 已经是去角色化之后的形态**。全链 grep ``roles`` / ``role_permissions`` / ``role_id``
**零命中**。结论：旧 RBAC 三表属于「**迁移链存在之前**」的历史遗留，
只有**早年 ``create_all`` 建的库**才可能有。故本迁移对现代库是 **纯 no-op**
（探测不到三表 → 不回填；``DROP ... IF EXISTS`` 全部落空），对老库才是实际清理点。

严格六步，顺序不可调换
----------------------
① ``ALTER TABLE users ADD COLUMN IF NOT EXISTS permissions`` / ``token_version`` /
   ``mcp_token_version``（幂等）—— 先有列才能回填。DEFAULT 与 ``models.User`` 的
   ``server_default`` 必须一字不差。
② 探测旧结构是否还在（三表 + ``users.role_id`` 列）。只有「三表俱在**且** role_id 列还在」
   才认为需要回填；否则说明已迁移过或是全新库。
③ 回填 + 白名单清洗：``role -> role_permissions -> permissions`` 三跳聚合成字符串数组，
   并顺手把不在白名单里的历史残留码（已下线权限、QA 造的脏码）丢掉。
   聚合口径 ``jsonb_agg(DISTINCT x ORDER BY x)`` 与 ``permissions.normalize_permissions()``
   的「去重 + 字典序」完全一致。
④ 管理员硬校验：迁移后必须至少有一个「启用且含 ``user:manage``」的用户，否则
   **抛 RuntimeError 让整个事务回滚**（三表原样保留，可修数据后重试）。
   这是本迁移唯一的不可逆风险点，宁可失败也不能把自己锁在系统外面。
⑤ ``ALTER TABLE users DROP COLUMN IF EXISTS role_id`` —— **必须先删列再删表**：
   role_id 上挂着指向 roles 的外键，列还在时 ``DROP TABLE roles`` 会被 FK 依赖挡住
   （本项目明令禁止用 CASCADE 掩盖依赖）。
⑥ 按「子表 -> 父表」DROP：``role_permissions -> permissions -> roles``。

Alembic 事务行为
----------------
``upgrade()`` 内 ``op.execute`` 跑在 alembic 的**单一迁移事务**里（PG 支持事务性 DDL），
任一步失败整体回滚，绝不会留下「列加了一半 / 表删了一半」的中间态 —— 与原实现
``async with engine.begin()`` 的语义一致。第 ④ 步的 ``RuntimeError`` 正依赖这一点。

⚠️ 权限码白名单**刻意冻结**而非 ``import app.permissions``
--------------------------------------------------------
``_VALID_PERMISSION_CODES`` 是**写下本迁移时**（2026-09-11）的 21 个码的**快照**，
与 ``0044`` 把权限数组字面写死的做法一致。理由：迁移必须**冻结当时语义** ——
若改为运行时 import，未来新增权限码会让这个历史迁移的**行为随版本漂移**
（老库被新码「清洗」成不同结果），破坏迁移链的可重放性。
**推论（有意为之）**：未来新增的权限码**不会**回填到已迁移过的历史用户 ——
那些用户从未被授予过新码，本就不该凭空获得。新码的授予走「系统权限模板 / 管理员界面」。

幂等性（存量库必须能直接 upgrade 上来）
--------------------------------------
生产库的真实状态是「alembic 到 0044 + ``init_db`` 已跑过」→ 三表早已被删、role_id 早无、
``permissions`` 已是规范化后的形态。故本迁移在生产库上：
① 三列 ``IF NOT EXISTS`` → no-op；② 探测不到三表 → ``need_backfill=False``；
③ 清洗的 ``IS DISTINCT FROM`` 条件 → 无变化行则不更新；④ 校验通过；
⑤⑥ 全部 ``IF EXISTS`` → no-op。**整体为纯 no-op。**

双路一致性
----------
本迁移落地后，``app/database.py::_migrate_roles_to_user_permissions`` 与迁移侧
**互为 no-op 兜底**（谁先跑都行）。由 ``tests/api/test_alembic_migration.py`` 的
12 类对象差分 + 种子数据差分用例，以及新增的去角色化守卫用例钉死。
"""
from typing import Union

from alembic import op
import sqlalchemy as sa

revision: str = "d9e0f1a2b3c4"
down_revision: Union[str, None] = "c8d9e0f1a2b3"  # 0044 D1 对账缺口修补
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

# 权限码冻结快照（2026-09-11 当时，共 21 个）—— 详见模块 docstring 的理由说明。
_VALID_PERMISSION_CODES: list[str] = [
    'commissioning:read', 'commissioning:report', 'commissioning:write',
    'dashboard:view', 'library:read', 'library:write',
    'logistics:write', 'match:write', 'module:commissioning',
    'module:contract', 'module:library', 'party:read',
    'party:write', 'payment:read', 'payment:write',
    'print_template_edit', 'purchase:read', 'purchase:write',
    'supply:read', 'supply:write', 'user:manage',
]

_ADMIN_CODE = "user:manage"

# 三表按「子表 -> 父表」顺序删（⑥）。
_LEGACY_TABLES_IN_DROP_ORDER = ("role_permissions", "permissions", "roles")


def upgrade() -> None:
    bind = op.get_bind()

    # ---------- ① 加列（全部幂等） ----------
    op.execute(
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS permissions "
        "JSONB NOT NULL DEFAULT '[]'::jsonb"
    )
    # token_version：改密 / 重置密码后使旧 JWT 立即失效。
    # DEFAULT 0 与 models 侧 server_default=text("0") 一致；升级前签发、payload 中不带 "ver"
    # 的老令牌在 deps 里按 0 处理，故升级不强制重新登录。
    op.execute(
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS token_version "
        "INTEGER NOT NULL DEFAULT 0"
    )
    # mcp_token_version：MCP 服务令牌独立版本号（迁移 0036 已建，此处仅幂等兜底）。
    op.execute(
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS mcp_token_version "
        "INTEGER NOT NULL DEFAULT 0"
    )

    # ---------- ② 探测旧结构 ----------
    legacy_tables = set(
        bind.execute(
            sa.text(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = current_schema() "
                "AND table_name IN ('roles', 'permissions', 'role_permissions')"
            )
        ).scalars().all()
    )
    has_role_id = bool(
        bind.execute(
            sa.text(
                "SELECT 1 FROM information_schema.columns "
                "WHERE table_schema = current_schema() "
                "AND table_name = 'users' AND column_name = 'role_id'"
            )
        ).scalar()
    )
    need_backfill = (
        legacy_tables >= {"roles", "permissions", "role_permissions"} and has_role_id
    )

    # ---------- ③ 回填 + 白名单清洗 ----------
    # 先把异常值（NULL / 非数组，如裸 SQL 塞进来的 {} 或 "x"）统一压成 []，
    # 否则后面的 jsonb_array_elements_text 会直接报错炸掉整个迁移。
    op.execute(
        "UPDATE users SET permissions = '[]'::jsonb "
        "WHERE permissions IS NULL OR jsonb_typeof(permissions) <> 'array'"
    )

    _wl = sa.bindparam("whitelist", type_=sa.ARRAY(sa.String))

    if need_backfill:
        # 三跳聚合。⚠️ ``u.permissions`` 必须写全限定名：users 与子查询里的
        # permissions **表**同名，不限定会被解析成表引用而不是列。
        result = bind.execute(
            sa.text(
                "UPDATE users u SET permissions = COALESCE(("
                "    SELECT jsonb_agg(DISTINCT p.code ORDER BY p.code)"
                "      FROM role_permissions rp"
                "      JOIN permissions p ON p.id = rp.permission_id"
                "     WHERE rp.role_id = u.role_id"
                "       AND p.code = ANY(:whitelist)"
                "), '[]'::jsonb)"
            ).bindparams(_wl),
            {"whitelist": _VALID_PERMISSION_CODES},
        )
        print(f"[去角色化迁移] 已从角色三表回填 {result.rowcount} 个用户的权限")

    # 白名单清洗：无论是否回填都跑一遍（幂等），把历史残留 / 手工 SQL 塞进来的
    # 非法码清掉，并顺带把数组归一成「去重 + 字典序」。只更新真正有变化的行。
    cleaned = bind.execute(
        sa.text(
            "WITH normalized AS ("
            "    SELECT u.id,"
            "           COALESCE(("
            "               SELECT jsonb_agg(DISTINCT e.code ORDER BY e.code)"
            "                 FROM jsonb_array_elements_text(u.permissions) AS e(code)"
            "                WHERE e.code = ANY(:whitelist)"
            "           ), '[]'::jsonb) AS perms"
            "      FROM users u"
            ") "
            "UPDATE users u SET permissions = n.perms "
            "  FROM normalized n "
            " WHERE n.id = u.id AND u.permissions IS DISTINCT FROM n.perms"
        ).bindparams(_wl),
        {"whitelist": _VALID_PERMISSION_CODES},
    )
    if cleaned.rowcount:
        print(
            f"[去角色化迁移] 已规范化 {cleaned.rowcount} 个用户的权限数组"
            "（去重/排序/剔除非法码）"
        )

    # ---------- ④ 管理员硬校验 ----------
    total_users = bind.execute(sa.text("SELECT count(*) FROM users")).scalar() or 0
    admin_count = (
        bind.execute(
            sa.text(
                # ⚠️ 必须写 CAST(:x AS JSONB) 而不是 :x::jsonb —— SQLAlchemy 的
                #    text() 绑定参数正则带 (?![:\w$]) 负向前瞻，``:admin_json::jsonb``
                #    里的参数名后面紧跟冒号，会**不被识别为绑定参数**而原样下发，
                #    最终由 PG 抛 "syntax error at or near :"。
                "SELECT count(*) FROM users "
                "WHERE is_active AND permissions @> CAST(:admin_json AS JSONB)"
            ),
            {"admin_json": f'["{_ADMIN_CODE}"]'},
        ).scalar()
        or 0
    )

    if total_users and not admin_count:
        if need_backfill:
            # 抛异常 -> alembic 事务回滚 -> 三张表与 role_id 列原样保留，修完数据重试即可。
            raise RuntimeError(
                f"[去角色化迁移] 中止：回填后没有任何「启用且含 {_ADMIN_CODE}」的用户，"
                f"继续执行会导致无人能管理系统。迁移已回滚（角色三表原样保留）。"
                f"请先在旧库中确认管理员角色确实绑定了 {_ADMIN_CODE} 权限，或手工执行："
                f"UPDATE users SET permissions = permissions || '[\"{_ADMIN_CODE}\"]'::jsonb "
                f"WHERE username = 'admin'; 然后重跑迁移。"
            )
        print(
            f"[去角色化迁移] 库中 {total_users} 个用户但无人拥有 {_ADMIN_CODE}，"
            "系统将无人可管理用户与权限。"
        )

    # ---------- ⑤ 先删 users.role_id 列（连带其指向 roles 的外键） ----------
    op.execute("ALTER TABLE users DROP COLUMN IF EXISTS role_id")

    # ---------- ⑥ 再按「子表 -> 父表」删三张表（不使用 CASCADE） ----------
    for tbl in _LEGACY_TABLES_IN_DROP_ORDER:
        op.execute(f"DROP TABLE IF EXISTS {tbl}")

    if need_backfill:
        print(
            "[去角色化迁移] 完成：已删除 users.role_id 与 "
            "roles/permissions/role_permissions 三表。"
        )


def downgrade() -> None:
    """回退本迁移。

    ⚠️ **downgrade 不是数据恢复路径**。三张旧 RBAC 表的**结构与数据均已不可还原**
    （回填时做过白名单清洗，原始 role->permission 映射已丢弃）。

    本 downgrade 只把 ``users.role_id`` 列与三张空表**按原结构重建**，使迁移链可回退、
    ``alembic upgrade`` 可重放；**不尝试恢复任何行**。这与项目既有惯例一致
    （见 ``0025`` / ``0044`` 的 downgrade 声明）。
    """
    # 反转 ⑥：按「父表 -> 子表」重建（先建被引用的父表）。
    op.execute(
        "CREATE TABLE IF NOT EXISTS roles ("
        "    id SERIAL PRIMARY KEY,"
        "    name VARCHAR(64) NOT NULL UNIQUE,"
        "    description VARCHAR(255)"
        ")"
    )
    op.execute(
        "CREATE TABLE IF NOT EXISTS permissions ("
        "    id SERIAL PRIMARY KEY,"
        "    code VARCHAR(64) NOT NULL UNIQUE,"
        "    label VARCHAR(128)"
        ")"
    )
    op.execute(
        "CREATE TABLE IF NOT EXISTS role_permissions ("
        "    role_id INTEGER NOT NULL REFERENCES roles(id) ON DELETE CASCADE,"
        "    permission_id INTEGER NOT NULL REFERENCES permissions(id) ON DELETE CASCADE,"
        "    PRIMARY KEY (role_id, permission_id)"
        ")"
    )
    # 反转 ⑤：重建 role_id 列 + 指向 roles 的外键（列名与历史形态一致即可）。
    op.execute(
        "ALTER TABLE users ADD COLUMN IF NOT EXISTS role_id INTEGER "
        "REFERENCES roles(id)"
    )
    # 反转 ①：**刻意不删** permissions / token_version / mcp_token_version 三列 ——
    # 它们是现行 schema 的一部分（models.User 仍在使用），删掉会让 ORM 与库结构不一致。
