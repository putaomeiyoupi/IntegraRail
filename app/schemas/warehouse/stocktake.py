"""Pydantic 数据模型 —— 仓库管理域 · 盘点（R-0336 4C：从 warehouse.py 按域拆出）。"""
from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, Field

from ..common import MAX_QTY, ORMModel

WarehouseType = Literal["main", "project", "temp"]
OwnerType = Literal["self", "customer", "supplier", "other"]
InboundBizType = Literal["purchase_in", "return_in", "other_in"]
OutboundBizType = Literal["project_out", "sale_out", "scrap_out", "other_out"]


class StocktakeCreate(BaseModel):
    warehouse_id: int
    scope_type: Literal["all", "partial"] = "all"
    material_ids: Optional[List[int]] = None      # scope_type=partial 时按物料筛选
    location_ids: Optional[List[int]] = None      # scope_type=partial 时按库位筛选
    remark: Optional[str] = Field(default=None, max_length=2000)


class StocktakeCountRow(BaseModel):
    item_id: int
    count_qty: Optional[float] = Field(default=None, ge=0, le=MAX_QTY)
    diff_reason: Optional[str] = Field(default=None, max_length=500)


class StocktakeCountIn(BaseModel):
    rows: List[StocktakeCountRow] = Field(min_length=1)


class StocktakeRecheckRow(BaseModel):
    item_id: int
    recheck_qty: float = Field(ge=0, le=MAX_QTY)
    diff_reason: Optional[str] = Field(default=None, max_length=500)


class StocktakeRecheckIn(BaseModel):
    rows: List[StocktakeRecheckRow] = Field(min_length=1)


class StocktakeItemRead(ORMModel):
    id: int
    material_id: int
    material_code: Optional[str] = None
    material_name: Optional[str] = None
    unit: Optional[str] = None
    location_id: Optional[int] = None
    location_code: Optional[str] = None
    book_qty: float
    book_amount: float
    book_avg_cost: float
    count_qty: Optional[float] = None
    recheck_qty: Optional[float] = None
    final_qty: Optional[float] = None
    diff_qty: float
    diff_amount: float
    diff_reason: Optional[str] = None
    remark: Optional[str] = None


class StocktakeRead(ORMModel):
    id: int
    order_no: str
    warehouse_id: int
    warehouse_name: Optional[str] = None
    # 2026-12-28（走查 H-10）：库位管理开关（工作台据此渲染库位下拉；此前缺该字段导致下拉永不出现）
    location_enabled: bool = False
    status: str
    scope_type: str
    total_items: int
    diff_items: int
    counted_by: Optional[int] = None
    counted_at: Optional[datetime] = None
    recheck_by: Optional[int] = None
    recheck_at: Optional[datetime] = None
    posted_by: Optional[int] = None
    posted_at: Optional[datetime] = None
    voided_at: Optional[datetime] = None
    void_reason: Optional[str] = None
    remark: Optional[str] = None
    created_at: Optional[datetime] = None
    items: List[StocktakeItemRead] = []


# ------------------------------ 套装（BOM） ------------------------------
