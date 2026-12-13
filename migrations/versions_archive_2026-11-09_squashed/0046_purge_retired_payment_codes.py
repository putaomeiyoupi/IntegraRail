"""0046 清理退役权限码 payment:read / payment:write

背景
----
`payment:read` / `payment:write` 是**退役码**：2026-08-08（设计决策 Q2=A2a）把合同子资源的
独立 gate 统一改为 ``make_contract_dep("{type}:read|write")`` 之后，**全仓再无任何闸门消费
它们** —— 但码本身一直留在 `_CATALOG` 与内置模板里，经 ``GET /permissions`` 下发到前端勾选
矩阵，造成「**可勾但不生效**」的误导：用户勾了「查看收付款」后，「我的权限」卡片（`users.js`
的 `myPermsCardHtml`）还会把它回显出来，实际权限毫无变化。

2026-09-11 决策：**整体移除**。``app/permissions.py::_CATALOG`` 已删除这两个码（21 → 19），
本迁移负责把**存量数据**同步收敛。

为什么这一步不是可选项
----------------------
``0044_d1_parity_fixes.py`` 把 4 个系统内置模板的权限数组**字面写死**插入
``permission_templates``（其中含 ``payment:read`` / ``payment:write``），而
``app/permissions.py::ensure_system_permission_templates`` 的语义是
「**name 存在即跳过、绝不覆盖**」。于是在只删码、不改数据的情况下：

  ① 存量模板**永远**带着退役码；
  ② 管理员用内置模板新建用户 → ``POST /users`` 的 payload 含 ``payment:read``
     → ``normalize_permissions(strict=True)`` 判定为**非法权限码** → **400**
     （实测报错：``存在非法权限码：payment:read``）。

即「不改存量数据」会让界面上的一条主流程（模板建用户）**直接报错**，故本迁移消除该故障。

清理范围
--------
① ``permission_templates.permissions`` —— **阻塞级**，理由见上；
② ``users.permissions`` —— 无害但一并收敛：否则「我的权限」卡片会落到
   `users.js` 的「其他」兜底分组里，显示裸码 ``payment:read``。

幂等性
------
两条 UPDATE 都以「**该行确实含退役码**」为前提（子查询 EXISTS），只做**减法**：
删除两个已知无用的码，不触碰任何其它权限码，也**不改变任何账号的实际能力**
（这两个码本就不参与任何判定）。重复执行第二次无行可更新 → 纯 no-op。

与 0045「冻结白名单」的关系
---------------------------
``0045`` 的 ``_VALID_PERMISSION_CODES`` 是**写下时的 21 码快照**，**刻意不随版本漂移**
（见其模块 docstring）。本迁移同样**不 import** `app.permissions`，而是**显式列举**两个
删除目标码 —— 目的相同：迁移行为必须冻结在写下它的那一刻。

Alembic 事务行为
----------------
两条 ``op.execute`` 跑在 alembic 的**单一迁移事务**里，任一条失败整体回滚，不会留下
「模板清洗了、用户没清洗」的中间态。
"""
from typing import Union

import sqlalchemy as sa
from alembic import op

revision: str = "e0f1a2b3c4d5"
down_revision: Union[str, None] = "d9e0f1a2b3c4"  # 0045 去角色化进链
branch_labels: Union[str, None] = None
depends_on: Union[str, None] = None

# 本次移除的两个退役码（显式列举，**刻意不** import app.permissions —— 见模块 docstring）
_RETIRED = ("payment:read", "payment:write")

# ⚠️ 兼容性说明：这里刻意**不用** `jsonb ?| text[]`。该运算符对「数组元素」的检查是
# PostgreSQL 12 才支持的（9.4 起的 `?|` 只查**对象顶层 key**），而
# `jsonb_array_elements_text` / `jsonb_agg` 自 9.4 即可用 —— 用后者可避免依赖 PG 版本。
# 同时用 `ORDER BY elem` 重建数组，保持与 `normalize_permissions()` 一致的「字典序」存储口径。
_STRIP_TEMPLATES = sa.text(
    """
    UPDATE permission_templates AS t
       SET permissions = COALESCE((
             SELECT jsonb_agg(elem ORDER BY elem)
               FROM jsonb_array_elements_text(t.permissions) AS elem
              WHERE elem NOT IN ('payment:read', 'payment:write')
           ), '[]'::jsonb)
     WHERE EXISTS (
             SELECT 1 FROM jsonb_array_elements_text(t.permissions) AS e
              WHERE e IN ('payment:read', 'payment:write')
           )
    """
)

_STRIP_USERS = sa.text(
    """
    UPDATE users AS u
       SET permissions = COALESCE((
             SELECT jsonb_agg(elem ORDER BY elem)
               FROM jsonb_array_elements_text(u.permissions) AS elem
              WHERE elem NOT IN ('payment:read', 'payment:write')
           ), '[]'::jsonb)
     WHERE EXISTS (
             SELECT 1 FROM jsonb_array_elements_text(u.permissions) AS e
              WHERE e IN ('payment:read', 'payment:write')
           )
    """
)


def upgrade() -> None:
    # ① 系统内置权限模板（阻塞级：不清则「模板建用户」报 400）
    op.execute(_STRIP_TEMPLATES)
    # ② 用户直连权限（收敛「我的权限」卡片上的裸码）
    op.execute(_STRIP_USERS)


def downgrade() -> None:
    """**不可逆**：退役码不再写回。

    它们本就不产生任何效果（无闸门消费），回填只会恢复「可勾但不生效」的误导。
    若将来重新需要收付款的独立权限，应当**新增**一个语义明确的码（并同步
    `_CATALOG` / 模板 / `EXPECTED_CODES` 三处，见 GUIDE §3.4），而不是复活这两个。
    """
    pass
