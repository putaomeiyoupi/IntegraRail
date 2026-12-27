"""Pydantic 数据模型 —— 调试管理域 · 项目树 / 分类树（R-0336 4C：从 commissioning.py 按域拆出）。"""
from datetime import datetime
from typing import Optional

from pydantic import BaseModel, Field, field_validator

from ..common import ORMModel


class _NameStripped:
    """名称字段统一 strip + 非空（B5-20）：`"   "` 不得落成空串。"""

    @field_validator("name", check_fields=False)
    @classmethod
    def _strip_name(cls, v):
        if v is None:
            return v
        s = v.strip()
        if not s:
            raise ValueError("名称不能为空或纯空白")
        return s


class ProjectNodeCreate(_NameStripped, BaseModel):
    """新建项目节点。parent_id 缺省 = 根（项目一级）。

    ⚠️ `contract_id`：**建根时可省略**（= 无合同的内部项目，2026-12-13 订正）；
    建子节点时也省略 —— 子节点一律**继承父节点的合同**（父为 None 则同样无合同）。
    传了且与父不同 ⇒ 400（子节点不能自己选合同）。
    """
    contract_id: Optional[int] = None
    parent_id: Optional[int] = None
    name: str = Field(min_length=1, max_length=200)
    node_type: Optional[str] = Field(default=None, max_length=50)  # 类型标记(站点/车站…)，自由文本
    code: Optional[str] = Field(default=None, max_length=50)
    sort_order: int = 0
    remark: Optional[str] = Field(default=None, max_length=2000)


class ProjectNodeUpdate(_NameStripped, BaseModel):
    """改节点（改名/类型/排序/启停/备注/所属合同）。

    ⚠️ `contract_id` 三态：**不传** = 不改；传 `null` = 清空（仅树根，级联子树）；
    传 id = 补挂/更换（仅树根，级联子树）。靠 `model_fields_set` 区分前两者。
    """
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
    contract_id: Optional[int] = None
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
class CommissioningCategoryCreate(_NameStripped, BaseModel):
    """向某项目分类树加节点。parent_id 缺省 = 该项目分类树顶级（系统级）。"""
    project_id: int
    parent_id: Optional[int] = None
    name: str = Field(min_length=1, max_length=200)
    sort_order: int = 0
    remark: Optional[str] = Field(default=None, max_length=2000)


class CommissioningCategoryUpdate(_NameStripped, BaseModel):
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
