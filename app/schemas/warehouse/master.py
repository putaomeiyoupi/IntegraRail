"""Pydantic 数据模型 —— 仓库管理域 · 仓库 / 库位 / 库存（R-0336 4C：从 warehouse.py 按域拆出）。"""
from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, Field

from ..common import ORMModel

WarehouseType = Literal["main", "project", "temp"]
OwnerType = Literal["self", "customer", "supplier", "other"]
InboundBizType = Literal["purchase_in", "return_in", "other_in"]
OutboundBizType = Literal["project_out", "sale_out", "scrap_out", "other_out"]


class WarehouseCreate(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    warehouse_type: WarehouseType = "main"
    # 所有者：默认自有；非自有必须给对应标识（服务端按 owner_type 校验，DB 有 CK 兜底）
    owner_type: OwnerType = "self"
    owner_customer_id: Optional[int] = None
    owner_supplier_id: Optional[int] = None
    owner_name: Optional[str] = Field(default=None, max_length=150)
    is_default: bool = False
    # v4：客户/供应商没有实体仓时建的虚拟仓（用于统计，同样参与入/出）
    is_virtual: bool = False
    address: Optional[str] = Field(default=None, max_length=255)
    manager_user_id: Optional[int] = None
    location_enabled: bool = False
    sort_order: int = 0
    remark: Optional[str] = Field(default=None, max_length=2000)


class WarehouseUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    warehouse_type: Optional[WarehouseType] = None
    owner_type: Optional[OwnerType] = None
    owner_customer_id: Optional[int] = None
    owner_supplier_id: Optional[int] = None
    owner_name: Optional[str] = Field(default=None, max_length=150)
    is_default: Optional[bool] = None
    is_virtual: Optional[bool] = None
    address: Optional[str] = Field(default=None, max_length=255)
    manager_user_id: Optional[int] = None
    location_enabled: Optional[bool] = None
    is_active: Optional[bool] = None
    sort_order: Optional[int] = None
    remark: Optional[str] = Field(default=None, max_length=2000)


class WarehouseOptionRead(ORMModel):
    """**下拉候选**专用最小字段集（`GET /warehouse/options`）。

    为什么单列一个模型：合同页的下单/到货弹窗只需要「选哪个仓」，却要因此持有
    ``warehouse:read``（该码同时放行库存、流水、单据）—— 跨模块过度授权。
    options 端点按 ``warehouse:read`` **或** ``supply:read`` / ``purchase:read`` 放行，
    但只回这些不敏感的档案字段：**不含地址、负责人、备注、创建人，也不含任何库存合计**。
    ``is_active`` 必须回传：前端要能区分「没有仓」与「有仓但已停用」（提示语不同）。
    """
    id: int
    code: str
    name: str
    warehouse_type: str
    owner_type: str = "self"
    owner_customer_id: Optional[int] = None
    owner_supplier_id: Optional[int] = None
    owner_label: Optional[str] = None
    is_default: bool = False
    is_virtual: bool = False
    is_active: bool = True
    sort_order: int = 0


class WarehouseRead(ORMModel):
    id: int
    code: str
    name: str
    warehouse_type: str
    owner_type: str = "self"
    owner_customer_id: Optional[int] = None
    owner_supplier_id: Optional[int] = None
    owner_name: Optional[str] = None
    owner_label: Optional[str] = None  # 派生：自有 / 客户:名字 / 供应商:名字 / 其他:名称
    is_default: bool = False
    is_virtual: bool = False
    address: Optional[str] = None
    manager_user_id: Optional[int] = None
    manager_name: Optional[str] = None
    location_enabled: bool
    is_active: bool
    sort_order: int
    remark: Optional[str] = None
    created_at: Optional[datetime] = None
    # 合计（列表页展示用；由聚合查询回填）
    sku_count: int = 0
    total_qty: float = 0.0
    total_amount: float = 0.0


class LocationCreate(BaseModel):
    warehouse_id: int
    code: str = Field(min_length=1, max_length=40)
    name: str = Field(min_length=1, max_length=120)
    zone: Optional[str] = Field(default=None, max_length=60)
    sort_order: int = 0
    remark: Optional[str] = Field(default=None, max_length=2000)


class LocationUpdate(BaseModel):
    code: Optional[str] = Field(default=None, min_length=1, max_length=40)
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    zone: Optional[str] = Field(default=None, max_length=60)
    is_active: Optional[bool] = None
    sort_order: Optional[int] = None
    remark: Optional[str] = Field(default=None, max_length=2000)


class LocationRead(ORMModel):
    id: int
    warehouse_id: int
    warehouse_name: Optional[str] = None
    code: str
    name: str
    zone: Optional[str] = None
    is_active: bool
    sort_order: int
    remark: Optional[str] = None
    qty: float = 0.0


# ------------------------------ 库存 ------------------------------
class StockReservationRead(ORMModel):
    id: int
    material_id: int
    warehouse_id: int
    supply_item_id: int
    supply_shipment_id: int
    qty: float
    status: str
    consumed_transfer_id: Optional[int] = None
    created_by: Optional[int] = None
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None


class StockBalanceRead(ORMModel):
    id: int
    warehouse_id: int
    warehouse_code: str
    warehouse_name: str
    location_id: Optional[int] = None
    location_code: Optional[str] = None
    material_id: int
    material_code: str
    material_name: str
    unit: Optional[str] = None
    spec: Optional[str] = None
    qty: float
    amount: float
    # 2026-12-28（走查 M-15）：余额分两栏 —— pending_* 是待检量（客户退回待检，
    # 未检验放行，不计入可用 qty/amount，也不能被出库/调拨/组装/预留消耗）。
    pending_qty: float = 0.0
    pending_amount: float = 0.0
    avg_cost: float
    # R-0327：口径标注。serial = 个别计价（成本来自个体台账，余额是同口径汇总）；
    #   quantity = 移动加权平均。**两者不可相加后再当"库存金额"比较**，
    #   混排报表必须分列显示并标注口径。
    tracking_mode: str = "quantity"
    # v4：库存页需要区分「我方 / 客户库存 / 供应商采购发出量（虚拟仓）」
    owner_type: Optional[str] = None
    owner_name: Optional[str] = None
    is_virtual: bool = False
    updated_at: Optional[datetime] = None


class StockPendingLogRead(ORMModel):
    """待检量台账流水一行（M-15）。"""
    id: int
    warehouse_id: int
    material_id: int
    biz_type: str
    biz_label: str = ""
    qty_delta: float
    amount_delta: float
    unit_cost: float = 0.0
    balance_qty: float
    balance_amount: float
    doc_type: Optional[str] = None
    doc_id: Optional[int] = None
    doc_no: Optional[str] = None
    doc_item_id: Optional[int] = None
    remark: Optional[str] = None
    operator_id: Optional[int] = None
    operator_name: Optional[str] = None
    occurred_at: Optional[datetime] = None


class PendingReleaseIn(BaseModel):
    """检验放行请求（M-15）：把待检量按数量转为可用库存。"""
    warehouse_id: int
    material_id: int
    qty: float = Field(gt=0)
    remark: Optional[str] = Field(default=None, max_length=200)


class PendingReleaseRead(ORMModel):
    """检验放行结果。"""
    warehouse_id: int
    material_id: int
    released_qty: float
    released_amount: float
    unit_cost: float
    pending_qty: float
    pending_amount: float
    available_qty: float
    available_amount: float


class StockMoveRead(ORMModel):
    id: int
    warehouse_id: int
    warehouse_name: str
    location_id: Optional[int] = None
    location_code: Optional[str] = None
    material_id: int
    material_code: str
    material_name: str
    unit: Optional[str] = None
    biz_type: str
    biz_label: Optional[str] = None
    qty_delta: float
    amount_delta: float
    unit_cost: float
    balance_qty: float
    balance_amount: float
    doc_type: Optional[str] = None
    doc_id: Optional[int] = None
    doc_no: Optional[str] = None
    source_type: Optional[str] = None
    source_no: Optional[str] = None
    operator_id: Optional[int] = None
    operator_name: Optional[str] = None
    occurred_at: Optional[datetime] = None
    remark: Optional[str] = None
    # R-0291 P2：来源标识与合同维度（L1）
    entry_origin: str = "manual"
    purchase_contract_id: Optional[int] = None
    supply_contract_id: Optional[int] = None


# ------------------------------ 入库 ------------------------------

class ProjectNodeOptionRead(BaseModel):
    """仓库项目领用节点候选（WP5 / H3）：最小字段集。

    只回 `id / name / code / level / contract_id`；不含客户、金额、备注、设备数。
    `contract_id` 为空的节点仍返回（前端按现有逻辑禁用并提示「未关联合同，不能领用」）。
    """
    id: int
    name: str
    code: Optional[str] = None
    level: int = 1
    contract_id: Optional[int] = None
