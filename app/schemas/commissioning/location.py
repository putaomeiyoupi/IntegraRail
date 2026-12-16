"""Pydantic 数据模型 —— 调试管理域 · 位置树（2026-12-16 新增）。

位置树与系统分类树同型：挂项目根（project_id）、任意深度（parent_id 自引用）、
每项目一棵；一期不绑定设备/模板，不参与冻结/滞留。
"""
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field

from ..common import ORMModel


class CommissioningLocationCreate(BaseModel):
    """向某项目的位置树加节点。parent_id 缺省 = 该项目位置树顶级。

    ``project_id`` 必须是项目树根（parent_id IS NULL）—— 业务层校验后 400。
    """
    project_id: int
    parent_id: Optional[int] = None
    name: str = Field(min_length=1, max_length=200)
    code: Optional[str] = Field(default=None, max_length=50)
    node_type: Optional[str] = Field(default=None, max_length=50)
    sort_order: int = 0
    remark: Optional[str] = Field(default=None, max_length=2000)


class CommissioningLocationUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=200)
    code: Optional[str] = Field(default=None, max_length=50)
    node_type: Optional[str] = Field(default=None, max_length=50)
    sort_order: Optional[int] = None
    is_active: Optional[bool] = None
    remark: Optional[str] = Field(default=None, max_length=2000)


class CommissioningLocationRead(ORMModel):
    id: int
    project_id: int
    parent_id: Optional[int] = None
    name: str
    code: Optional[str] = None
    node_type: Optional[str] = None
    sort_order: int = 0
    is_active: bool = True
    remark: Optional[str] = None
    level: int = 1
    has_children: bool = False
    created_at: Optional[datetime] = None
