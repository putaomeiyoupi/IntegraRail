"""0044 D1 对账缺口修补：numbering_templates 触发器 + CR 模板行 + 4 个内置权限模板

来源：D1 对账实测（报告 `docs/d1_schema_reconcile_2026-09-11.md`）。
`alembic upgrade head` 与 `init_db()` 两条路径经 12 类对象全量差分后，确认 3 处
**只有 init_db 一侧建出** 的缺口。本迁移把迁移侧补齐，使「全新建库」与「存量库自愈」
产出同一份 schema / 数据。

补齐的三项
----------
1. **``trg_numbering_templates_updated_at`` 触发器**
   项目自定约定（见 `0018_print_templates.py` 顶部注释）：新增带 ``updated_at`` 的表时，
   迁移里要建触发器 **并** 同步 ``app/database.py::_AUDIT_UPDATED_AT_TABLES``。
   ``0018``（print_templates）/ ``0021``（permission_templates）都照做了，
   **``0025``（numbering_templates）只做了后半** —— 表建了、列建了、init_db 清单也加了，
   唯独迁移里漏了 ``CREATE TRIGGER``。
   实测后果：``alembic upgrade head`` 建出的库里，``numbering_templates.updated_at``
   **在 UPDATE 时不会自动刷新**（行为探针实证：UPDATE 前后值不变）。

2. **``CR``（调试记录号）模板行**
   ``0025`` 的 ``_DEFAULT_ROWS`` 只有 **12** 行，而 ``app/database.py`` 的
   ``INSERT ... ON CONFLICT DO NOTHING`` 有 **13** 行（多 ``CR``）→
   ``app/numbering.py::TEMPLATE_DEFS`` 出厂快照也是 13 项。
   后果：迁移侧建库缺 ``CR`` 行，调试记录取号无配置。

3. **4 个系统内置权限模板**
   ``0021`` 自认「只建表不建数据」；这 4 个模板此前**只由 init_db 启动期**
   （``app/permissions.py::ensure_system_permission_templates``）预置。
   后果：迁移侧建库「有功能没模板」。

**为什么改这里而不是改 ``0025``**：``0025`` 在生产库上早已执行完毕，修改它对存量库
零效果；而新增迁移对「全新库」与「存量库」都生效。历史迁移保持不可变，是迁移链的基本原则。

幂等性（存量库必须能直接 upgrade 上来）
--------------------------------------
生产库的真实状态是 **「alembic 已到 0043 + init_db 已跑过」** ——
也就是说**触发器已经存在、13 行里的 ``CR`` 已经存在、4 个模板已经存在**。
故本迁移三处全部写成幂等形式，重复执行均为 no-op：
  - 触发器：``DROP TRIGGER IF EXISTS`` + ``CREATE TRIGGER``（与 init_db 同款写法）；
  - ``CR`` 行：``ON CONFLICT (template_key) DO NOTHING``；
  - 权限模板：``ON CONFLICT (name) DO NOTHING``（**绝不覆盖管理员调整过的权限**）。

双路一致性
----------
本迁移落地后，``app/database.py`` 的三段实现（``_AUDIT_UPDATED_AT_TABLES`` 清单、
13 行 ``INSERT``、``ensure_system_permission_templates`` 调用）与迁移侧**互为 no-op 兜底**：
谁先跑都行，谁后跑都是空操作。由 ``tests/api/test_alembic_migration.py`` 的
12 类对象差分 + 种子数据差分用例钉死。
"""
from typing import Union

from alembic import op
import sqlalchemy as sa

revision: str = "c8d9e0f1a2b3"
down_revision: Union[str, None] = "b7c8d9e0f1a2"  # 0043 用户管理审计表
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

_TRIGGER_NAME = "trg_numbering_templates_updated_at"
_TRIGGER_TABLE = "numbering_templates"

# CR=调试记录号（第 13 行）。前 12 行由 0025 插入，此处只补这一行。
_CR_ROW = ("CR", "调试记录号", "CR", "{PREFIX}-{SEQ:3}")

# 4 个系统内置模板 = app/permissions.py::_SYSTEM_TEMPLATES 的出厂快照；
# permissions 数组 = normalize_permissions(DEFAULT_USER_PERMISSIONS[preset])
# 的输出（去重 + 白名单过滤 + 字典序），与 API 写入 users.permissions 的口径严格一致。
_SYSTEM_TEMPLATE_ROWS: list[tuple[str, str, list[str]]] = [
    (
        "商务专员",
        "系统内置：与演示账号 sales 权限一致",
        ["commissioning:read", "commissioning:report", "commissioning:write",
         "dashboard:view", "match:write", "module:commissioning", "module:contract",
         "party:read", "payment:read", "supply:read", "supply:write"],
    ),
    (
        "采购专员",
        "系统内置：与演示账号 purchase 权限一致",
        ["dashboard:view", "match:write", "module:contract", "party:read",
         "payment:read", "purchase:read", "purchase:write"],
    ),
    (
        "财务专员",
        "系统内置：与演示账号 finance 权限一致",
        ["dashboard:view", "match:write", "module:contract", "payment:read",
         "payment:write", "purchase:read", "supply:read"],
    ),
    (
        "只读查看员",
        "系统内置：与演示账号 viewer 权限一致",
        ["commissioning:read", "dashboard:view", "module:commissioning",
         "module:contract", "party:read", "payment:read", "purchase:read",
         "supply:read"],
    ),
]

_INSERT_TEMPLATE = sa.text(
    "INSERT INTO permission_templates (name, description, permissions, is_system) "
    "VALUES (:name, :description, CAST(:permissions AS JSONB), true) "
    "ON CONFLICT (name) DO NOTHING"
)


def upgrade() -> None:
    # ---------- 1. numbering_templates 的 updated_at 触发器 ----------
    # 先 DROP IF EXISTS：生产库的该触发器已由 init_db 建出，直接 CREATE 会 DuplicateObject。
    op.execute(f"DROP TRIGGER IF EXISTS {_TRIGGER_NAME} ON {_TRIGGER_TABLE}")
    op.execute(
        f"CREATE TRIGGER {_TRIGGER_NAME} BEFORE UPDATE ON {_TRIGGER_TABLE} "
        f"FOR EACH ROW EXECUTE FUNCTION set_updated_at()"
    )

    # ---------- 2. 补 CR（调试记录号）模板行 ----------
    op.execute(
        sa.text(
            "INSERT INTO numbering_templates (template_key, label, prefix, format) "
            "VALUES (:k, :label, :prefix, :fmt) "
            "ON CONFLICT (template_key) DO NOTHING"
        ).bindparams(k=_CR_ROW[0], label=_CR_ROW[1], prefix=_CR_ROW[2], fmt=_CR_ROW[3])
    )

    # ---------- 3. 4 个系统内置权限模板 ----------
    import json

    for name, description, perms in _SYSTEM_TEMPLATE_ROWS:
        op.execute(
            _INSERT_TEMPLATE.bindparams(
                name=name,
                description=description,
                permissions=json.dumps(perms, ensure_ascii=False),
            )
        )


def downgrade() -> None:
    """回退本迁移。

    ⚠️ 与 ``0025`` 同款声明：**downgrade 不是数据恢复路径**。
    权限模板的权限可能已被管理员在界面上调整过，此处只按「名字 + is_system」删除
    系统内置的 4 行，不触碰管理员自建模板（``is_system=false``）。
    """
    for name, _description, _perms in _SYSTEM_TEMPLATE_ROWS:
        op.execute(
            sa.text(
                "DELETE FROM permission_templates WHERE name = :name AND is_system = true"
            ).bindparams(name=name)
        )
    op.execute(
        sa.text("DELETE FROM numbering_templates WHERE template_key = :k").bindparams(
            k=_CR_ROW[0]
        )
    )
    op.execute(f"DROP TRIGGER IF EXISTS {_TRIGGER_NAME} ON {_TRIGGER_TABLE}")
