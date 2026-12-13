"""Pydantic 数据模型 —— 调试管理域 · 节点级权限（R-0336 4C：从 commissioning.py 按域拆出）。"""
from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, Field

from ..common import ORMModel

from .node import ProjectNodeRead
from .record import StageRead


class CommissioningPermSaveItem(BaseModel):
    """矩阵 diff 单条（对齐资料库 library_acl）：grant=True=勾选/建行，False=取消/删行。"""
    user_id: int
    node_id: int
    access: Literal["read", "write"]
    grant: bool = True


class CommissioningPermSaveRequest(BaseModel):
    items: List[CommissioningPermSaveItem] = Field(default_factory=list)


class CommissioningPermSaveResult(BaseModel):
    granted: int = 0
    revoked: int = 0


class CommissioningPermRowRead(ORMModel):
    id: int
    user_id: int
    username: Optional[str] = None   # 回填
    node_id: int
    node_name: Optional[str] = None  # 回填
    access: Literal["read", "write"]


class CommissioningMatrixRead(ORMModel):
    """权限矩阵一次性载荷（前端复用资料库 ACL widget）。"""
    users: List[dict] = Field(default_factory=list)   # [{id, username, full_name}]
    nodes: List[ProjectNodeRead] = Field(default_factory=list)  # 全树（含授权所需层级）
    grants: List[CommissioningPermRowRead] = Field(default_factory=list)


# ---- 阶段级授权（v3.0 §12.5，A7 定案：挂「资源授权 → 调试管理节点」下第三个子段）----
class StagePermSaveItem(BaseModel):
    """阶段授权 diff 单条（形状对齐 `CommissioningPermSaveItem`，但目标是 `stage_id`）。

    ⚠️ `access` **本轮恒 `'write'`**（阶段授权是写权限的特化；读侧不受约束，§12.5）。
    保留该字段是为了与节点级授权形状一致（前端复用同一 widget），**不是**暗示读侧可用。
    """
    user_id: int
    stage_id: int
    access: Literal["read", "write"] = "write"
    grant: bool = True


class StagePermSaveRequest(BaseModel):
    items: List[StagePermSaveItem] = Field(default_factory=list)


class StagePermRowRead(ORMModel):
    id: int
    user_id: int
    username: Optional[str] = None   # 回填
    stage_id: int
    access: Literal["read", "write"] = "write"


class StageMatrixRead(ORMModel):
    """阶段授权矩阵载荷（A7：左=项目列表→阶段，右=用户 × 阶段）。

    ⚠️ 与节点级矩阵**分开**（不塞进 `CommissioningMatrixRead`）：两者列语义不同
    （node_id vs stage_id），混用会让前端 widget 出现"这一列到底指哪个"的歧义。
    """
    users: List[dict] = Field(default_factory=list)      # [{id, username, full_name}]
    stages: List[StageRead] = Field(default_factory=list)  # 全部阶段（含 project_id 供左栏分组）
    grants: List[StagePermRowRead] = Field(default_factory=list)


