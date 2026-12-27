"""Pydantic 数据模型 —— 仓库管理域 · 概览 / 对账 / 往来统计（R-0336 4C：从 warehouse.py 按域拆出）。"""
from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, Field, field_validator

from ..common import ORMModel

WarehouseType = Literal["main", "project", "temp"]
OwnerType = Literal["self", "customer", "supplier", "other"]
InboundBizType = Literal["purchase_in", "return_in", "other_in"]
OutboundBizType = Literal["project_out", "sale_out", "scrap_out", "other_out"]


class WarehouseMeta(BaseModel):
    """前端下拉与筛选用的枚举字典（单点来自 models/warehouse.py 的常量）。"""
    warehouse_types: List[dict]
    inbound_biz_types: List[dict]
    outbound_biz_types: List[dict]
    move_biz_types: List[dict]        # 库存流水筛选（R-0262）：全部 biz_type + 中文标签
    doc_statuses: List[dict]
    transfer_statuses: List[dict]
    stocktake_statuses: List[dict]


class WarehouseOverview(BaseModel):
    warehouse_count: int
    active_warehouse_count: int
    sku_count: int
    total_qty: float
    total_amount: float
    transit_qty: float
    transit_amount: float
    low_stock_count: int
    # 待过账草稿数（自动生成机制上线后，「漏过账」成为新的失败模式）
    pending_inbound: int = 0
    pending_outbound: int = 0


class ReconcileIssue(BaseModel):
    """一条账实差异。``group`` 用于分组，``key`` 是可读定位串。"""
    group: str
    key: str
    expected: float
    actual: float
    note: str = ""


class ArrivalDestDeviationRow(BaseModel):
    arrival_no: str
    order_no: str
    ordered_to: str   # 下单收货仓名
    arrived_at: str   # 实际到仓名
    qty: float


class ArrivalDestDeviation(BaseModel):
    """观察项：采购到货「实际到仓」与「下单收货仓」不一致的比例。

    **不是差异**（不进 ``issues``、不影响 ``ok``）—— 同一条采购明细分批到不同仓是
    允许的业务，这里只统计它有多常见，用来决定要不要收紧成硬约束。
    """
    total: int = 0        # 可比对的到货单数（有下单单号、未作废）
    deviated: int = 0     # 其中实际到仓 ≠ 下单收货仓 的单数
    unlinked: int = 0     # 没有下单单号、无法比对 的单数
    samples: List[ArrivalDestDeviationRow] = []


class ReconcileResult(BaseModel):
    """对账结果（聚合响应，**不是**某行的读取模型 ⇒ 不叫 `*Read`、不继承 ORMModel）。

    ⚠️ 2026-11-09 删除 `since` / `excluded_legacy` 两个字段及其背后的「仓库启用前
    历史单据默认排除」机制，理由见 `routers/warehouse.py::reconcile` 的 docstring。
    """
    ok: bool
    checked_at: datetime
    issue_count: int
    issues: List[ReconcileIssue]
    # R-0328：疑似重复**待核实**条数。它不是「账不平」——
    #   数量物料的两条路径都合法，只是可能重复。所以单独计数，不混进 issues。
    overlap_pending: int = 0
    # 观察项：到货仓 ≠ 下单仓 的分布（不影响 ok / issue_count）
    arrival_dest_deviation: Optional[ArrivalDestDeviation] = None


class PartyAddressRead(ORMModel):
    """地址簿条目（仓库侧下拉用；完整 CRUD 在 P2 的 /party-addresses）。"""
    id: int
    customer_id: Optional[int] = None
    supplier_id: Optional[int] = None
    label: str
    address: str
    contact: Optional[str] = None
    phone: Optional[str] = None
    is_default: bool = False
    is_active: bool = True
    display: Optional[str] = None  # 派生：label·address（下拉显示）

class PartyAddressCreate(BaseModel):
    """地址簿新增：**必须且只能**挂一个主体（客户 or 供应商），DB 有 `ck_pa_one_party` 兜底。"""
    customer_id: Optional[int] = None
    supplier_id: Optional[int] = None
    label: str = Field(default="收货地址", max_length=40)
    address: str = Field(min_length=1, max_length=255)
    contact: Optional[str] = Field(default=None, max_length=50)
    phone: Optional[str] = Field(default=None, max_length=40)
    is_default: bool = False

    @field_validator("address", mode="before")
    @classmethod
    def _address_stripped(cls, v):
        """B5-42：去首尾空白后再判非空（纯空白不得落成空串地址）。"""
        if isinstance(v, str):
            v = v.strip()
        return v


class PartyAddressUpdate(BaseModel):
    """地址簿编辑。

    ⚠️ **不允许改挂靠主体**（customer_id / supplier_id 不在可改字段里）：换主体等于换一条地址，
    直接新建即可 —— 允许改会绕过「每主体一个默认地址」的索引判定（先清旧默认、再改主体，
    中间态可能撞唯一索引）。
    """
    label: Optional[str] = Field(default=None, max_length=40)
    address: Optional[str] = Field(default=None, min_length=1, max_length=255)
    contact: Optional[str] = Field(default=None, max_length=50)
    phone: Optional[str] = Field(default=None, max_length=40)
    is_default: Optional[bool] = None
    is_active: Optional[bool] = None

    @field_validator("address", mode="before")
    @classmethod
    def _address_stripped(cls, v):
        """B5-42：去首尾空白后再判非空（`"   "` 不得把已有地址改成空串）。"""
        if isinstance(v, str):
            v = v.strip()
        return v


# ------------------------------ 客户交付统计 ------------------------------
# 注：原 `FromSourceIn`（业务单据 → 仓库单据的手动生成入参）已于 2026-11-09 删除。
# 对应的 `from-*` 端点早已移除，仓库单据现在只由 purchase / supply 在到货事务内
# 通过 `warehouse_service.create_movement_*` 自动生成 —— 不存在"手动补齐"入口。
class CustomerSummaryRow(BaseModel):
    material_id: int
    material_code: Optional[str] = None
    material_name: Optional[str] = None
    unit: Optional[str] = None
    on_hand_qty: float = 0
    on_hand_amount: float = 0
    delivered_qty: float = 0
    delivered_amount: float = 0


class CustomerWarehouseRow(BaseModel):
    warehouse_id: int
    warehouse_name: str
    is_default: bool = False
    sku_count: int = 0
    on_hand_qty: float = 0
    on_hand_amount: float = 0


class CustomerSummary(BaseModel):
    """客户处「现存多少 + 累计交付多少」。

    - 现存：该客户名下**所有客户仓**的余额（非自有仓，不计入我方库存）；
    - 交付：从这些仓出库的 + 自有仓直发该客户的（`to_customer_id`），只算已过账。
    """
    customer_id: int
    customer_name: str
    warehouses: List[CustomerWarehouseRow] = []
    on_hand_qty: float = 0
    on_hand_amount: float = 0
    delivered_qty: float = 0
    delivered_amount: float = 0
    rows: List[CustomerSummaryRow] = []


# ------------------------------ 供应商采购量（v4 §6.2） ------------------------------
class SupplierSummaryRow(BaseModel):
    material_id: int
    material_code: Optional[str] = None
    material_name: Optional[str] = None
    unit: Optional[str] = None
    purchase_qty: float = 0        # 采购发出量 = 供应商仓负余额的绝对值
    purchase_amount: float = 0


class SupplierWarehouseRow(BaseModel):
    warehouse_id: int
    warehouse_name: str
    is_default: bool = False
    is_virtual: bool = False
    sku_count: int = 0
    purchase_qty: float = 0
    purchase_amount: float = 0


class SupplierSummary(BaseModel):
    """供应商采购量（按仓 / 按物料汇总，UI 取绝对值显示）。"""
    supplier_id: int
    supplier_name: str
    warehouses: List[SupplierWarehouseRow] = []
    purchase_qty: float = 0
    purchase_amount: float = 0
    rows: List[SupplierSummaryRow] = []

