"""Pydantic 数据模型 —— 仓库管理域 · 出入库 / 调拨（R-0336 4C：从 warehouse.py 按域拆出）。"""
from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

from ..common import MAX_AMOUNT, MAX_QTY, ORMModel

WarehouseType = Literal["main", "project", "temp"]
OwnerType = Literal["self", "customer", "supplier", "other"]
InboundBizType = Literal["purchase_in", "return_in", "other_in"]
OutboundBizType = Literal["project_out", "sale_out", "scrap_out", "other_out"]


class InboundItemIn(BaseModel):
    material_id: int
    qty: float = Field(gt=0, le=MAX_QTY)
    unit_price: float = Field(default=0, ge=0, le=MAX_AMOUNT)
    location_id: Optional[int] = None
    remark: Optional[str] = Field(default=None, max_length=500)


class InboundCreate(BaseModel):
    warehouse_id: int
    biz_type: InboundBizType = "other_in"
    supplier_id: Optional[int] = None
    source_type: Optional[str] = Field(default=None, max_length=30)
    source_id: Optional[int] = None
    source_no: Optional[str] = Field(default=None, max_length=60)
    remark: Optional[str] = Field(default=None, max_length=2000)
    items: List[InboundItemIn] = Field(min_length=1)


class InboundUpdate(BaseModel):
    """仅草稿可改（单头 + 整表替换明细）。"""
    # 草稿可改仓：仓选错时不必「作废重来」—— 自动生成的单不允许单独作废，
    # 若不能改仓就成了死路。库位会按新仓重新校验。
    warehouse_id: Optional[int] = None
    supplier_id: Optional[int] = None
    remark: Optional[str] = Field(default=None, max_length=2000)
    items: Optional[List[InboundItemIn]] = None


class InboundItemRead(ORMModel):
    id: int
    row_no: int
    material_id: int
    material_code: Optional[str] = None
    material_name: Optional[str] = None
    unit: Optional[str] = None
    location_id: Optional[int] = None
    location_code: Optional[str] = None
    qty: float
    unit_price: float
    amount: float
    remark: Optional[str] = None


class InboundRead(ORMModel):
    id: int
    order_no: str
    warehouse_id: int
    warehouse_name: Optional[str] = None
    biz_type: str
    source_type: Optional[str] = None
    source_id: Optional[int] = None
    source_no: Optional[str] = None
    supplier_id: Optional[int] = None
    supplier_name: Optional[str] = None
    status: str
    total_qty: float
    total_amount: float
    applicant_id: Optional[int] = None
    posted_by: Optional[int] = None
    posted_by_name: Optional[str] = None
    posted_at: Optional[datetime] = None
    voided_at: Optional[datetime] = None
    void_reason: Optional[str] = None
    remark: Optional[str] = None
    created_at: Optional[datetime] = None
    items: List[InboundItemRead] = []


# ------------------------------ 出库 ------------------------------
class OutboundItemIn(BaseModel):
    material_id: int
    qty: float = Field(gt=0, le=MAX_QTY)
    location_id: Optional[int] = None
    remark: Optional[str] = Field(default=None, max_length=500)
    # R-0291 P3-B：一物一码物料必须指定具体件（扫码）。数量物料忽略本字段。
    #   ⚠️ 不做「未指定就 FIFO 代选」：代选在出库场景等于替操作员决定发哪台，
    #      售后追溯时会说不清「为什么是这台」。宁可要求扫。
    asset_ids: Optional[List[int]] = None


class OutboundCreate(BaseModel):
    warehouse_id: int
    biz_type: OutboundBizType = "other_out"
    recipient: Optional[str] = Field(default=None, max_length=120)
    project_node_id: Optional[int] = None
    # ---- 来源单据（由采购/供货单据生成时写入；手工建单为空）----
    source_type: Optional[str] = Field(default=None, max_length=30)
    source_id: Optional[int] = None
    source_no: Optional[str] = Field(default=None, max_length=60)
    # 收货地址快照（外部事实会变，历史单必须留当时的值）
    delivery_address: Optional[str] = Field(default=None, max_length=255)
    # 客户交付统计依据：**客户仓出库必须留空**（客户由 warehouses.owner_customer_id 推导）
    to_customer_id: Optional[int] = None
    remark: Optional[str] = Field(default=None, max_length=2000)
    items: List[OutboundItemIn] = Field(min_length=1)


class OutboundUpdate(BaseModel):
    # 2026-12-28（走查 H-06）：显式拒绝未知字段 —— 此前 biz_type 被静默忽略，
    # 界面能改却从未生效；现编辑时业务类型禁用且不提交，若仍有客户端提交 biz_type 直接 422。
    model_config = ConfigDict(extra="forbid")
    # 同 InboundUpdate：草稿可改仓（改到客户仓时 to_customer_id 必须为空，由端点校验）
    warehouse_id: Optional[int] = None
    recipient: Optional[str] = Field(default=None, max_length=120)
    project_node_id: Optional[int] = None
    delivery_address: Optional[str] = Field(default=None, max_length=255)
    to_customer_id: Optional[int] = None
    remark: Optional[str] = Field(default=None, max_length=2000)
    items: Optional[List[OutboundItemIn]] = None


class OutboundItemRead(ORMModel):
    id: int
    row_no: int
    material_id: int
    material_code: Optional[str] = None
    material_name: Optional[str] = None
    unit: Optional[str] = None
    location_id: Optional[int] = None
    location_code: Optional[str] = None
    qty: float
    unit_cost: float
    amount: float
    remark: Optional[str] = None
    # R-0291 P3-B：该行已绑定的一物一码件（2026-12-10 补）。
    #   读出来是为了**草稿再编辑**：只提交数量不提交 asset_ids 会被
    #   `_validate_asset_picks` 判「只选了 0 件」⇒ 编辑一次就保存不了。
    asset_ids: List[int] = []


class OutboundRead(ORMModel):
    id: int
    order_no: str
    warehouse_id: int
    warehouse_name: Optional[str] = None
    biz_type: str
    recipient: Optional[str] = None
    project_node_id: Optional[int] = None
    project_node_name: Optional[str] = None
    source_type: Optional[str] = None
    source_id: Optional[int] = None
    source_no: Optional[str] = None
    delivery_address: Optional[str] = None
    to_customer_id: Optional[int] = None
    to_customer_name: Optional[str] = None
    status: str
    total_qty: float
    total_amount: float
    applicant_id: Optional[int] = None
    posted_by: Optional[int] = None
    posted_by_name: Optional[str] = None
    posted_at: Optional[datetime] = None
    voided_at: Optional[datetime] = None
    void_reason: Optional[str] = None
    remark: Optional[str] = None
    created_at: Optional[datetime] = None
    items: List[OutboundItemRead] = []


# ------------------------------ 调拨 ------------------------------
class TransferItemIn(BaseModel):
    material_id: int
    qty: float = Field(gt=0, le=MAX_QTY)
    from_location_id: Optional[int] = None
    to_location_id: Optional[int] = None
    remark: Optional[str] = Field(default=None, max_length=500)


class TransferCreate(BaseModel):
    from_warehouse_id: int
    to_warehouse_id: int
    # 来源单据（由移交记录生成时写入；手工建单为空）
    source_type: Optional[str] = Field(default=None, max_length=30)
    source_id: Optional[int] = None
    source_no: Optional[str] = Field(default=None, max_length=60)
    remark: Optional[str] = Field(default=None, max_length=2000)
    items: List[TransferItemIn] = Field(min_length=1)


class TransferUpdate(BaseModel):
    from_warehouse_id: Optional[int] = None
    to_warehouse_id: Optional[int] = None
    remark: Optional[str] = Field(default=None, max_length=2000)
    items: Optional[List[TransferItemIn]] = None


class TransferItemRead(ORMModel):
    id: int
    row_no: int
    material_id: int
    material_code: Optional[str] = None
    material_name: Optional[str] = None
    unit: Optional[str] = None
    from_location_id: Optional[int] = None
    from_location_code: Optional[str] = None
    to_location_id: Optional[int] = None
    to_location_code: Optional[str] = None
    qty: float
    unit_cost: float
    amount: float
    remark: Optional[str] = None


class TransferRead(ORMModel):
    id: int
    order_no: str
    from_warehouse_id: int
    from_warehouse_name: Optional[str] = None
    to_warehouse_id: int
    to_warehouse_name: Optional[str] = None
    source_type: Optional[str] = None
    source_id: Optional[int] = None
    source_no: Optional[str] = None
    status: str
    # v4：统一移动单分类与模式（procurement / delivery / transfer；one_step / two_step）
    movement_type: Optional[str] = None
    mode: Optional[str] = None
    total_qty: float
    total_amount: float
    shipped_by: Optional[int] = None
    shipped_at: Optional[datetime] = None
    received_by: Optional[int] = None
    received_at: Optional[datetime] = None
    voided_at: Optional[datetime] = None
    void_reason: Optional[str] = None
    remark: Optional[str] = None
    created_at: Optional[datetime] = None
    items: List[TransferItemRead] = []


class TransitRow(BaseModel):
    """在途明细（status=shipped 的调拨单展开）。"""
    order_id: int
    order_no: str
    from_warehouse_id: int
    from_warehouse_name: str
    to_warehouse_id: int
    to_warehouse_name: str
    material_id: int
    material_code: str
    material_name: str
    unit: Optional[str] = None
    qty: float
    amount: float
    shipped_at: Optional[datetime] = None


# ------------------------------ 盘点 ------------------------------
