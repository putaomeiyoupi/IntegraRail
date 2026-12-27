"""Pydantic 数据模型（请求/响应校验与序列化）—— 包形态。

域：acl

⚠️ 本文件由审计批次 C 从 `app/schemas.py` 机械拆出，**内容逐字未改**；
新增/修改模型请改本文件，不要再去找 `app/schemas.py`（已不存在）。
"""
from .common import ORMModel
from datetime import datetime
from pydantic import BaseModel, Field
from typing import List, Optional

# ------------------------- 合同级多维权限（T3） -------------------------
# ⚠️ 权限码合法性统一由路由层依赖 app.permissions.normalize_permissions() 兜底并抛 400，
#    本处**刻意不做**枚举校验（避免与 permissions._CATALOG 两份清单漂移）。
class ContractPermissionGrant(BaseModel):
    """授予/拒绝：在指定合同上给用户某权限码（UPSERT 幂等，无 409）。"""

    user_id: int = Field(gt=0, description="目标用户 id")
    contract_type: str = Field(description="'supply' | 'purchase'")
    contract_id: int = Field(gt=0, description="合同 id（同类型内唯一，跨类型不全局唯一）")
    permission_code: str = Field(description="权限码，必须以 contract_type + ':' 开头")
    effect: str = Field(default="grant", description="'grant' | 'deny'")
    source: Optional[str] = Field(default=None, description="审计来源：matrix | contract_tab | api")


class ContractPermissionRevoke(BaseModel):
    """撤销：删除指定合同上用户某权限码（幂等，无此行则返回 ok=False）。"""

    user_id: int = Field(gt=0)
    contract_type: str
    contract_id: int = Field(gt=0)
    permission_code: str
    source: Optional[str] = Field(default=None)


class ContractPermissionUpdate(BaseModel):
    """批量落库（矩阵「保存」按钮）：给定某用户在指定合同的全部期望权限映射 {code: effect}。

    路由层据此与现有行做 diff：缺失或 effect 不同 → grant/deny；现有但不在期望集 → revoke。
    """

    user_id: int = Field(gt=0)
    contract_type: str
    contract_id: int = Field(gt=0)
    grants: dict[str, str] = Field(default_factory=dict, description="{permission_code: 'grant'|'deny'}")
    source: Optional[str] = Field(default=None)


class ContractPermissionFilter(BaseModel):
    """列表查询过滤条件（全可选）。"""

    user_id: Optional[int] = None
    contract_type: Optional[str] = None
    contract_id: Optional[int] = None


class UserContractPermissionRead(ORMModel):
    id: int
    user_id: int
    contract_type: str
    contract_id: int
    permission_code: str
    effect: str
    granted_by: int
    created_at: Optional[datetime] = None


class EffectiveUserItem(BaseModel):
    """在某合同上某权限码 effective 命中（即「实际拥有」）的用户。"""

    user_id: int
    username: str
    is_super_admin: bool
    global_codes: List[str] = Field(default_factory=list)
    contract_effect: Optional[str] = None  # 该用户在此合同上此码的 effect：grant | deny | None
    effective: bool = True


class ContractPermissionMatrixRow(BaseModel):
    """矩阵一行：某用户在某合同上的全局权限 + 合同级 effect 映射。"""

    user_id: int
    username: str
    # F5-02：矩阵行是合同级授权段的**行来源**（后端全量用户，含停用）⇒ 带上展示所需的姓名/状态。
    full_name: Optional[str] = None
    is_active: bool = True
    is_super_admin: bool
    global_codes: List[str] = Field(default_factory=list)
    contract_effects: dict[str, str] = Field(default_factory=dict)  # code -> 'grant'|'deny'


class ContractPermissionMatrix(BaseModel):
    contract_type: str
    contract_id: int
    rows: List[ContractPermissionMatrixRow] = Field(default_factory=list)


class ContractPermissionApplyResult(BaseModel):
    granted: List[str] = Field(default_factory=list)
    revoked: List[str] = Field(default_factory=list)


class ContractPermissionAuditRead(ORMModel):
    """合同级权限变更审计（审计查询中心，仅管理员）。"""

    id: int
    actor_id: int
    actor_name: Optional[str] = None  # 操作人 username（audits router 回填，仅展示不落库）
    target_user_id: int
    target_user_name: Optional[str] = None  # 被操作人 username（同上）
    contract_type: str
    contract_id: int
    permission_code: Optional[str] = None
    action: str  # grant / revoke / cascade_delete
    effect: Optional[str] = None  # grant / deny
    source: Optional[str] = None  # matrix / contract_tab / api
    created_at: Optional[datetime] = None


class RoundingAdjustmentRead(ORMModel):
    """尾差补差审计（审计查询中心，仅管理员）。"""

    id: int
    owner_type: str  # supply / purchase
    owner_id: int
    line_table: str  # supply_items / purchase_items
    line_id: int
    total_amount: Optional[float] = None
    lines_sum: Optional[float] = None
    diff: Optional[float] = None  # 本次补差量（±0.01）
    adjusted_amount: Optional[float] = None
    created_by: Optional[int] = None
    creator: Optional[str] = None  # 触发人 username（audits router 回填，仅展示不落库）
    created_at: Optional[datetime] = None
