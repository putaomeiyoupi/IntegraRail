"""Pydantic 数据模型 —— 仓库管理域 · BOM / 配套（R-0336 4C：从 warehouse.py 按域拆出）。"""
from datetime import datetime
from typing import List, Literal, Optional

from pydantic import BaseModel, Field

from ..common import MAX_QTY

WarehouseType = Literal["main", "project", "temp"]
OwnerType = Literal["self", "customer", "supplier", "other"]
InboundBizType = Literal["purchase_in", "return_in", "other_in"]
OutboundBizType = Literal["project_out", "sale_out", "scrap_out", "other_out"]


class BomRowCreate(BaseModel):
    """新增一条 BOM 组成（父件来自 URL）。"""
    component_material_id: int
    qty_per: float = Field(gt=0, le=MAX_QTY)
    remark: Optional[str] = Field(default=None, max_length=255)
    # 变更原因（P1 / B2 三级锁）：L1（已进合同、未下单）时**必填**（应用层校验，
    # 空白/纯空格 → 400）；L0 可选。落 `material_bom_changes.reason`。
    reason: Optional[str] = Field(default=None, max_length=200)


class BomRowUpdate(BaseModel):
    """修改 BOM 行：只允许改用量 / 启用状态 / 备注（父件与子件不可改）。"""
    qty_per: Optional[float] = Field(default=None, gt=0, le=MAX_QTY)
    is_active: Optional[bool] = None
    remark: Optional[str] = Field(default=None, max_length=255)
    # 同 BomRowCreate.reason：L1 必填，L0 可选。
    reason: Optional[str] = Field(default=None, max_length=200)


class BomNodeRow(BaseModel):
    """树形子表的一行（**扁平 + depth**，前端按 depth 缩进）。"""
    id: int
    material_id: int
    material_code: Optional[str] = None
    material_name: Optional[str] = None
    unit: Optional[str] = None
    qty_per: float            # 相对**直接父件**
    qty_total: float          # 相对**根成品**（1 个成品需要多少）
    depth: int                # 根的直接子件 = 1
    is_active: bool = True
    path: str = ""            # 可读层级路径（A → B → D）
    remark: Optional[str] = None
    #: 本行所属的**父件** id（`material_boms.product_material_id`）。
    #: 行内按钮（改用量/停用/删除）改的是「父件 → 本子件」这条边，锁由父件决定。
    parent_material_id: int = 0
    #: 该**父件**的 BOM 编辑级别（P1 / B3c）。行按钮的禁用必须按它判，
    #: 不能用「当前视图父件」—— 表格始终渲染整棵树，跨层级时两者不是一回事。
    parent_edit_state: str = "L0"
    #: **该子件自身作为父件**时的 BOM 编辑级别（P1 / B3c）。
    #: ⚠️ 与根成品的 `BomTreeOut.edit_state` 是**两个不同的对象**：根成品已下单（L2）时，
    #:    它下面的某个子装配可能从未进过合同（L0）—— 点「+ 子件」进去后仍应能改它的配方。
    #:    前端按「当前父件」取对应级别，不能一律用根的那一个。
    edit_state: str = "L0"


class BomTreeOut(BaseModel):
    material_id: int
    material_code: Optional[str] = None
    material_name: Optional[str] = None
    unit: Optional[str] = None
    #: 该父件的 BOM 编辑级别（P1 / B3c）：`L0` 自由改 / `L1` 需填原因 / `L2` 已锁定。
    #: 前端据此禁用控件与显示横幅 —— **判据真源仍是后端** `contract_rules.bom_edit_state`，
    #: 这里只是把它透出来（前端**不得**自己重算，否则两处口径会分叉）。
    edit_state: str = "L0"
    rows: List[BomNodeRow] = []


class KitBottleneck(BaseModel):
    material_code: Optional[str] = None
    material_name: Optional[str] = None
    unit: Optional[str] = None
    stock_qty: float = 0
    qty_per: float = 0        # 每 1 个成品需要的数量（沿路径累乘）
    path: str = ""


class KitTreeNode(BaseModel):
    material_id: int
    material_code: Optional[str] = None
    material_name: Optional[str] = None
    unit: Optional[str] = None
    qty_per: float = 0        # 相对直接父件
    qty_total: float = 0      # 相对成品
    stock_qty: float = 0
    available_by_this: float = 0
    depth: int = 1
    path: str = ""


class KitRow(BaseModel):
    product_material_id: int
    material_code: Optional[str] = None
    material_name: Optional[str] = None
    unit: Optional[str] = None
    available_qty: float
    bottleneck: Optional[KitBottleneck] = None
    tree: List[KitTreeNode] = []


# ------------------------------ 元数据 / 概览 ------------------------------
