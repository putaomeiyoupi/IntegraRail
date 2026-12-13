# -*- coding: utf-8 -*-
"""0064 系统内置权限模板补齐 `module:*` 准入码（R-0141 的**存量核查缺口**）

Revision ID: b4c5d6e7f8a9
Revises: e2b3c4d5f6a7
Create Date: 2026-09-26

## 现象：库里躺着 4 行「不自洽」的模板，而它能**直接吃掉用户权限**

2026-09-26 核查 R-0138 / R-0139 时发现：`permission_templates` 里 4 条系统内置模板
（商务专员 / 采购专员 / 财务专员 / 只读查看员）**全部**是「有层-2 权限、却没有 `module:*` 准入码」，
用真源函数 ``normalize_permissions()`` 直算一律 400：

    权限组合不自洽：match:write、party:read、supply:read、supply:write 需要先有 module:contract（访问合同管理）

危害两条（均在 dev 复现，非推断）：

① 在界面上编辑任意一条内置模板并保存 ⇒ **400**（R-0141 的不变量在拦它）；
② 在「权限」页对某个用户**「按模板填充」**这 4 条之一 ⇒ 前端 ``umNormalize()`` 会把
   "所属模块不在集合里"的码**全部剔除**（模板没勾任何准入 ⇒ 5 个码全被剔）⇒ ``norm = []``，
   而 ``upOnTplPick()`` 此时**已经先把两层清空**了 ⇒ 再点保存 = ``PATCH permissions=[]``
   ⇒ **该用户的权限被清空**。

## 根因：两条既有纪律叠出来的，不是谁写错了

``ensure_system_permission_templates()`` 的纪律是「**name 存在即跳过、绝不覆盖**」
（保护管理员在界面上改过的模板）；而 ``DEFAULT_USER_PERMISSIONS`` 之后**新增了 `module:*`
与 commissioning 三码**才有的这 4 条描述 ⋯⇒ 2026-08-31 建的那批旧行**永远不会被追上**。
⚠️ 同时暴露一个**核查口径缺口**：R-0141 落地时只核查了 `users`（0 个半状态，今日复查仍成立），
**没查 `permission_templates`** ⇒ 这一族一直没被看见。

## 动作：**只补不删**，且字面量是**冻结快照**

- 目标集合 = 各模板对应种子源（`DEFAULT_USER_PERMISSIONS` 的 sales / purchase / finance / viewer）
  在 **2026-09-26** 的内容（下表逐字冻结）。
- 动作 = **并集**：`permissions := permissions ∪ 目标`，排序口径与存储真源一致
  （``jsonb_agg(DISTINCT x ORDER BY x)``，见 `app/permissions.py` 约定 1）。
  ⇒ 管理员**额外加过**的码不会被抹掉；管理员**删过**的码会被补回 —— 这是刻意的：
  那正是让模板自己的描述（`系统内置：与演示账号 X 权限一致`）**重新成立**。
- 幂等：并集跑第二次结果不变；且「缺码才动」（`NOT (permissions @> 目标)`）。
- ⚠️ **本文件的字面量刻意不复用 `app/permissions.py`**（0060 / 0049 同一取舍）：
  迁移必须能在**没有应用代码**的环境里独立重放；将来种子源再变时**不指望本文件自动跟随**，
  是否要再修一次存量需另行判断。
"""
import sqlalchemy as sa
from alembic import op

revision = "b4c5d6e7f8a9"
down_revision = "e2b3c4d5f6a7"
branch_labels = None
depends_on = None

#: 冻结快照（2026-09-26）：模板名 → 目标权限集合（= 当时的种子源，逐字核对过）
FROZEN: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "商务专员",
        (
            "module:contract", "module:commissioning", "dashboard:view",
            "supply:read", "supply:write", "party:read", "match:write",
            "commissioning:read", "commissioning:write", "commissioning:report",
        ),
    ),
    (
        "采购专员",
        (
            "module:contract", "dashboard:view",
            "purchase:read", "purchase:write", "party:read", "match:write",
        ),
    ),
    (
        "财务专员",
        (
            "module:contract", "dashboard:view",
            "supply:read", "purchase:read", "match:write",
        ),
    ),
    (
        "只读查看员",
        (
            "module:contract", "module:commissioning", "dashboard:view",
            "supply:read", "purchase:read", "party:read", "commissioning:read",
        ),
    ),
)


def _pg_array(codes: tuple[str, ...]) -> str:
    """把权限码拼成 SQL 数组字面量。码是内部常量（无引号、无注入面），仍显式加引号。"""
    return "ARRAY[" + ", ".join("'" + c + "'" for c in codes) + "]"


def _count(bind, name: str):
    return bind.execute(
        sa.text(
            "SELECT coalesce(jsonb_array_length(permissions), 0) "
            "FROM permission_templates WHERE is_system AND name = :n"
        ),
        {"n": name},
    ).scalar()


def backfill(bind) -> list:
    """给内置模板补齐目标集合（**只补不删**）。返回 ``[(模板名, 前项数, 后项数), ...]``。

    ⚠️ 单函数便于行为用例直接驱动（`tests/api/test_migration_0064_template_admission.py`），
       不在测试里另抄一份 SQL（「照抄实现自证」项目已明令禁止）。
    ⚠️ 表不存在 / 该库没有这条内置模板（管理员删过）⇒ 静默跳过，不制造新行。
    """
    if bind.execute(sa.text("SELECT to_regclass('permission_templates')")).scalar() is None:
        return []
    out: list = []
    for name, target in FROZEN:
        before = _count(bind, name)
        if before is None:      # 该库没有这条内置模板 ⇒ 不凭空造
            continue
        arr = _pg_array(target)
        bind.execute(
            sa.text(
                f"""
                UPDATE permission_templates t
                   SET permissions = (
                       SELECT jsonb_agg(DISTINCT x ORDER BY x)
                         FROM (SELECT jsonb_array_elements_text(t.permissions) AS x
                               UNION
                               SELECT unnest({arr})) s)
                 WHERE t.is_system AND t.name = :n
                   AND NOT (t.permissions @> to_jsonb({arr}))
                """
            ),
            {"n": name},
        )
        out.append((name, int(before), int(_count(bind, name) or 0)))
    return out


def upgrade() -> None:
    rows = backfill(op.get_bind())
    if not rows:
        print("[0064 模板准入码回填] 无内置模板行（或表不存在）⇒ no-op")
        return
    for name, before, after in rows:
        flag = "补齐" if after > before else "已是目标集合"
        print(f"[0064 模板准入码回填] {name}：{before} → {after} 项（{flag}）")


def downgrade() -> None:
    """no-op：这是**数据修复**，把准入码删回去等于重新制造「编辑即 400、套用即清空」。"""
    print("[0064 模板准入码回填] downgrade 为 no-op（不回退数据修复）")
