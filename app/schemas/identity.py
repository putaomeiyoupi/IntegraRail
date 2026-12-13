"""Pydantic 数据模型（请求/响应校验与序列化）—— 包形态。

域：identity

⚠️ 本文件由审计批次 C 从 `app/schemas.py` 机械拆出，**内容逐字未改**；
新增/修改模型请改本文件，不要再去找 `app/schemas.py`（已不存在）。
"""
from .common import MIN_PASSWORD_LENGTH, ORMModel, _PASSWORD_POLICY_HELP, _check_password_policy
from datetime import datetime
from pydantic import BaseModel, Field, field_validator
from typing import List, Optional

# ------------------------- 用户与权限 -------------------------
# ⚠️ 已移除角色 RBAC 中间层：不再有 RoleRead / RoleCreate / PermissionRead。
#    用户权限直接以 users.permissions（JSONB 字符串数组）承载。
#    权限码白名单的唯一真源是 app/permissions.py::_CATALOG —— 此处**刻意不做**
#    枚举校验（避免 schema 与 _CATALOG 两份清单漂移），合法性统一由路由层
#    normalize_permissions() 兜底并抛 400。


class PermissionCatalogItem(BaseModel):
    """GET /permissions 的单个条目（权限码字典，供前端渲染勾选矩阵）。"""
    code: str
    label: str
    group: str


class UserCreate(BaseModel):
    """新建用户。permissions 缺省为空数组（= 仅能登录，看不到任何业务菜单）。"""
    username: str = Field(min_length=1, max_length=50)
    full_name: str = Field(default="", max_length=100)
    email: Optional[str] = Field(default=None, max_length=120)
    password: str = Field(min_length=MIN_PASSWORD_LENGTH, description=_PASSWORD_POLICY_HELP)
    permissions: List[str] = Field(default_factory=list)
    is_active: bool = True

    @field_validator("password")
    @classmethod
    def _v_password(cls, v: str) -> str:
        return _check_password_policy(v)


class UserUpdate(BaseModel):
    """编辑用户。全部字段可选，走 exclude_unset —— 不传即不动。

    ⚠️ permissions 语义是**整体替换**（不是增量合并）：传 [] 即清空该用户全部权限。
       与 JSONB 列「整体重新赋值才会被 SQLAlchemy 标脏」的写法天然一致。
    ⚠️ 刻意**不含** password：改密走 POST /users/{id}/reset-password（管理员）
       或 POST /auth/change-password（本人），避免密码混在普通资料 PATCH 里被误改。
    """
    full_name: Optional[str] = Field(default=None, max_length=100)
    email: Optional[str] = Field(default=None, max_length=120)
    permissions: Optional[List[str]] = None
    is_active: Optional[bool] = None


class UserRead(ORMModel):
    """用户读模型。⚠️ 绝不包含 password / hashed_password 等任何口令字段。"""
    id: int
    username: str
    full_name: str = ""
    email: Optional[str] = None
    permissions: List[str] = Field(default_factory=list)
    is_active: bool = True
    # MCP 明文读取开关（0053）。⚠️ 它只是**判定的一半** —— 还需该账号具备 `mcp:plaintext`
    # 权限才真正放行明文（见 app/mcp/auth.py::plaintext_allowed）。
    # 前端展示时**不要**把它单独当成结论（否则会出现「开关是开的但它读不到明文」的困惑）。
    mcp_allow_plaintext: bool = False
    # 上次登录留痕（R-0146 A1）：**只记最近一次成功登录**，用于让本人 / 管理员发现"不是我登的"。
    # ⚠️ 可空 —— 存量用户与从未登录过的账号都是 None，前端要按「暂无记录」呈现，别显示成 1970。
    last_login_at: Optional[datetime] = None
    last_login_ip: Optional[str] = None
    created_at: Optional[datetime] = None


class McpPlaintextIn(BaseModel):
    """设置某账号 MCP 令牌的明文读取开关（0053）。

    ⚠️ `allow=True` 时**要求目标账号已具备** `mcp:plaintext` 权限，否则路由层直接 400 ——
    不开这个前置校验就会出现「开关打开了但不生效」的静默无效。
    """
    allow: bool


class PermissionTemplateCreate(BaseModel):
    """新建用户权限模板。permissions 经路由层 normalize_permissions 白名单校验。"""
    name: str = Field(min_length=1, max_length=50)
    description: str = Field(default="", max_length=200)
    permissions: List[str] = Field(default_factory=list)


class PermissionTemplateUpdate(BaseModel):
    """编辑用户权限模板（PATCH 语义：不传的字段不动）。

    ⚠️ 系统内置模板（is_system=True）不可改名；permissions 整体替换。
    """
    name: Optional[str] = Field(default=None, min_length=1, max_length=50)
    description: Optional[str] = Field(default=None, max_length=200)
    permissions: Optional[List[str]] = None


class PermissionTemplateRead(ORMModel):
    """用户权限模板读模型。"""
    id: int
    name: str
    description: str = ""
    permissions: List[str] = Field(default_factory=list)
    is_system: bool = False
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class UserAdminAuditRead(ORMModel):
    """用户管理操作审计（审计查询中心 → 用户管理，仅管理员；审计 P2-#2）。"""

    id: int
    actor_id: int
    actor_name: Optional[str] = None  # 操作人 username（audits router 回填，仅展示不落库）
    # ⚠️ 可空：账号被物理删除后由 DB 置空（FK ON DELETE SET NULL）。
    #    因此**不要**用 target_user_id 判断「操作的是谁」——一律用 target_username 快照。
    target_user_id: Optional[int] = None
    target_username: str  # 冗余快照：id 被置空后仍能回答「当时操作的是哪个账号」
    action: str  # create_user / update_user / reset_password / issue_mcp_token / delete_user
    detail: Optional[dict] = None  # 变更摘要（before/after 或快照）；**绝不含密码材料**
    created_at: Optional[datetime] = None
