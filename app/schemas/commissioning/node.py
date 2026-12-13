"""Pydantic 数据模型 —— 调试管理域 · 项目树 / 分类树（R-0336 4C：从 commissioning.py 按域拆出）。"""
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field

from ..common import ORMModel


class ProjectNodeCreate(BaseModel):
    """新建项目节点。parent_id 缺省 = 根（项目一级）。

    ⚠️ `contract_id`：**建项目根时必填**，建子节点时可省略——子节点一律**继承父节点的合同**
    （2026-12-03 修正：原先要求每个子节点都传，既能传错、又让调用方被迫重复）。
    DB 层 contract_id 仍是 NOT NULL（R-0291 P3-B：有合同才有项目）。
    """
    contract_id: Optional[int] = None
    parent_id: Optional[int] = None
    name: str = Field(min_length=1, max_length=200)
    node_type: Optional[str] = Field(default=None, max_length=50)  # 类型标记(站点/车站…)，自由文本
    code: Optional[str] = Field(default=None, max_length=50)
    sort_order: int = 0
    remark: Optional[str] = Field(default=None, max_length=2000)


class ProjectNodeUpdate(BaseModel):
    """改节点（改名/类型/排序/启停/备注/所属合同）。"""
    contract_id: Optional[int] = None
    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    node_type: Optional[str] = Field(default=None, max_length=50)
    code: Optional[str] = Field(default=None, max_length=50)
    sort_order: Optional[int] = None
    is_active: Optional[bool] = None
    remark: Optional[str] = Field(default=None, max_length=2000)


class ProjectNodeRead(ORMModel):
    """项目树节点（扁平 + parent_id + 前端自组装）。

    - level：1 起（根=1=项目一级）；
    - has_children：是否有直接子节点（无子即叶子 → 可挂设备/分类）；
    - frozen_device_count：该节点直接设备中被冻结数（节点加子层后置冻结）。
    """
    id: int
    contract_id: int
    parent_id: Optional[int] = None
    code: Optional[str] = None
    name: str
    node_type: Optional[str] = None
    sort_order: int = 0
    is_active: bool = True
    remark: Optional[str] = None
    level: int = 1
    has_children: bool = False
    frozen_device_count: int = 0
    created_at: Optional[datetime] = None


# ---- 系统分类树（每项目一棵，任意深度） ----
class CommissioningCategoryCreate(BaseModel):
    """向某项目分类树加节点。parent_id 缺省 = 该项目分类树顶级（系统级）。"""
    project_id: int
    parent_id: Optional[int] = None
    name: str = Field(min_length=1, max_length=200)
    sort_order: int = 0
    remark: Optional[str] = Field(default=None, max_length=2000)


class CommissioningCategoryUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    sort_order: Optional[int] = None
    is_active: Optional[bool] = None
    remark: Optional[str] = Field(default=None, max_length=2000)


class CommissioningCategoryRead(ORMModel):
    id: int
    project_id: int
    parent_id: Optional[int] = None
    name: str
    sort_order: int = 0
    is_active: bool = True
    remark: Optional[str] = None
    level: int = 1
    has_children: bool = False
    device_count: int = 0
    template_count: int = 0
    subtree_device_count: int = 0
    subtree_template_count: int = 0
    created_at: Optional[datetime] = None


# ---- 设备调试模板 ----
