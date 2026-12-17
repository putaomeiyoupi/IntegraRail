"""Pydantic 数据模型 —— 仓库管理域 · 资产 / 退回 / 组装 / 重复核实（R-0336 4C：从 warehouse.py 按域拆出）。"""
from datetime import datetime
from typing import Dict, List, Literal, Optional

from pydantic import BaseModel, Field

from ..common import MAX_AMOUNT, MAX_QTY, ORMModel
# 调试历史段（跨域引用：仓库详情里展示调试记录）。⚠️ 只引 schema，不引 router ——
# commissioning 侧不反向依赖 warehouse，无环。
from ..commissioning.asset import AssetCommissioningRead

WarehouseType = Literal["main", "project", "temp"]
OwnerType = Literal["self", "customer", "supplier", "other"]
InboundBizType = Literal["purchase_in", "return_in", "other_in"]
OutboundBizType = Literal["project_out", "sale_out", "scrap_out", "other_out"]


class AssetReprintIn(BaseModel):
    """补打请求（R-0322）。只带备注 —— **不接受 asset_code**：补打就是补打同一个码。"""
    note: Optional[str] = Field(default=None, max_length=200)


class AssetReprintRead(BaseModel):
    """补打结果。`asset_code` 必须与补打前**逐字相同**（这是补打的定义）。"""
    asset_id: int
    asset_code: str
    label_status: str
    reprint_count: int
    reprinted_at: datetime


class InventoryAssetRead(ORMModel):
    """个体台账一行（R-0291 P2）。`asset_code` 终身不变。"""
    id: int
    asset_code: str
    material_id: int
    material_code_snapshot: str
    material_name: Optional[str] = None
    warehouse_id: Optional[int] = None
    warehouse_name: Optional[str] = None
    location_id: Optional[int] = None
    status: str
    unit_cost: float = 0
    vendor_serial: Optional[str] = None
    label_status: str = "pending"
    confirmed_at: Optional[datetime] = None
    inbound_doc_type: Optional[str] = None
    inbound_doc_id: Optional[int] = None
    inbound_at: Optional[datetime] = None
    # R-0291 P3-B：去向与交付确认
    customer_id: Optional[int] = None
    customer_name: Optional[str] = None
    contract_id: Optional[int] = None
    project_node_id: Optional[int] = None
    project_node_name: Optional[str] = None
    # P4：子件指向成品（组装后 b/c 挂到 a 上，用于「这台用了哪些零件」追溯）
    parent_asset_id: Optional[int] = None
    delivery_confirmed_at: Optional[datetime] = None
    delivery_confirmed_by: Optional[int] = None
    delivery_note: Optional[str] = None


class AssetConfirmIn(BaseModel):
    """资产交付确认（现场装机 → 客户仓）。附件另走 /attachments（owner_type='asset'）。"""
    note: Optional[str] = Field(default=None, max_length=500)

class ReturnItemIn(BaseModel):
    """客户退回一行。`disposition` 决定资产回到哪个状态（R-0291 P3）。"""
    material_id: int
    qty: float = Field(gt=0, le=MAX_QTY)
    # 一物一码物料**必填**且件数须等于 qty；数量记账物料（线缆、耗材）**不传**，按数量退回。
    # 判据是物料自己的 tracking_mode，不是入参 —— 前端传错会被服务端拒绝。
    asset_ids: Optional[List[int]] = None
    # usable = 可用退回（直接回 in_stock）；inspect = 待检退回（pending_inspection，不可被选中）
    disposition: Literal["usable", "inspect"] = "usable"
    remark: Optional[str] = Field(default=None, max_length=500)


class ReturnCreate(BaseModel):
    """客户退回单：客户仓 → 自有仓，一步完成（不经草稿）。"""
    customer_id: int
    to_warehouse_id: int
    items: List[ReturnItemIn] = Field(min_length=1)
    remark: Optional[str] = Field(default=None, max_length=2000)

class PurchaseReturnCreate(BaseModel):
    """采购退货单：自有仓 → 供应商仓，一步完成（R-0325）。

    供应商仓余额是「该供应商对我的累计销售额」（负数）。退货让它**向 0 靠近**，
    这是供应商仓唯一能「增加」的路径 —— 没有它，累计采购额只会虚高。
    """
    supplier_id: int
    from_warehouse_id: int
    items: List[ReturnItemIn] = Field(min_length=1)
    remark: Optional[str] = Field(default=None, max_length=2000)


class StocktakeScanIn(BaseModel):
    """扫码/人工录入一条现场记录。"""
    code: str = Field(min_length=1, max_length=40)
    method: Literal["scan", "manual"] = "scan"
    location_id: Optional[int] = None   # 盘点人当前所在库位（判「位置不符」用）
    note: Optional[str] = Field(default=None, max_length=200)


class StocktakeScanRead(BaseModel):
    id: int
    scanned_code: str
    matched: bool                       # 系统里有这个码
    asset_id: Optional[int] = None
    asset_code: Optional[str] = None
    material_name: Optional[str] = None
    status: Optional[str] = None
    warehouse_name: Optional[str] = None
    duplicated: bool = False            # 该码之前已被扫过（幂等命中）
    message: Optional[str] = None


class StocktakeIssueRead(BaseModel):
    """盘点问题清单一行（R-0291 P3，五分类 + 两异常）。"""
    kind: Literal[
        "location",      # 位置不符（库位）
        "warehouse",     # 位置不符（仓库）→ 自有仓调拨 / 客户仓退回
        "status",        # 状态不符（在途/已交付/待检/报废，现场却有）
        "missing",       # 系统有、现场无
        "unknown",       # 现场有、系统无
        "duplicate",     # 一物多码
        "material",      # 物料不符（码对、实物不对）
    ]
    code: Optional[str] = None
    asset_id: Optional[int] = None
    asset_code: Optional[str] = None
    material_name: Optional[str] = None
    location_name: Optional[str] = None
    detail: str = ""
    suggested: str = ""
    resolved: bool = False


class StocktakeResolveIn(BaseModel):
    """逐条处理。`action` 的可用值随问题类型不同，服务端会校验。"""
    code: str = Field(min_length=1, max_length=40)
    action: Literal[
        "missing",            # 确认丢失：资产置 missing
        "move_location",      # 挪库位：改资产 location
        "adopt",              # 现场建码补入库（unknown）
        "ignore",             # 忽略并留痕
        "handle_elsewhere",   # 转去别的单据处理（调拨 / 退回 / 补流程）
    ]
    location_id: Optional[int] = None
    material_id: Optional[int] = None
    warehouse_id: Optional[int] = None
    note: Optional[str] = Field(default=None, max_length=200)

class StocktakeScanRecordRead(ORMModel):
    """盘点现场记录一行（列表用；前端「已录入」清单）。"""
    id: int
    order_id: int
    asset_id: Optional[int] = None
    scanned_code: str
    scan_method: str = "scan"
    scanned_location_id: Optional[int] = None
    scanned_by: Optional[int] = None
    scanned_at: Optional[datetime] = None
    resolved_action: Optional[str] = None
    resolved_at: Optional[datetime] = None
    note: Optional[str] = None
    # 派生
    asset_code: Optional[str] = None
    material_name: Optional[str] = None

class OverlapReviewRead(ORMModel):
    """疑似重复核实记录（R-0328）。列名与表一致 —— 门禁 P4 要求新增列必须有 Read 出口。"""
    id: int
    move_id_auto: int
    move_id_manual: int
    status: str
    note: Optional[str] = None
    reviewed_by: Optional[int] = None
    reviewed_at: Optional[datetime] = None
    created_at: Optional[datetime] = None


class OverlapCandidateRow(BaseModel):
    """一条疑似重复候选（R-0328）。**只提示、不阻断**。"""
    auto_move_id: int
    manual_move_id: int
    warehouse_id: int
    warehouse_name: Optional[str] = None
    material_id: int
    material_name: Optional[str] = None
    qty: float
    auto_doc_no: Optional[str] = None
    manual_doc_no: Optional[str] = None
    auto_at: Optional[datetime] = None
    manual_at: Optional[datetime] = None
    status: str = "pending"        # pending / duplicate / both_ok
    note: Optional[str] = None


class OverlapReviewIn(BaseModel):
    status: Literal["duplicate", "both_ok", "pending"] = "both_ok"
    note: Optional[str] = Field(default=None, max_length=300)


class OverlapCandidateOut(BaseModel):
    window_days: int = 7
    rows: List[OverlapCandidateRow] = []


class AssemblyCreate(BaseModel):
    """组装 / 拆解（R-0291 P4）。拆解时 `asset_ids` 必填（逐台）。"""
    assembly_type: Literal["assemble", "disassemble"] = "assemble"
    warehouse_id: int
    product_material_id: int
    qty: float = Field(gt=0, le=MAX_QTY)
    asset_ids: Optional[List[int]] = None
    # 拆解时人工填的零件单价：{material_id: price}（预检发现无历史价的缺口）
    component_prices: Optional[Dict[int, float]] = None
    # R-0329：加工费（人工/外协），计入成品成本：成品成本 = Σ组件 + 加工费
    labor_cost: float = Field(default=0, ge=0, le=MAX_AMOUNT)
    labor_note: Optional[str] = Field(default=None, max_length=200)
    remark: Optional[str] = Field(default=None, max_length=2000)


class AssemblyLineRead(ORMModel):
    id: int
    direction: str
    material_id: int
    asset_id: Optional[int] = None
    qty: float
    unit_cost: float
    amount: float
    material_name: Optional[str] = None
    material_code: Optional[str] = None
    asset_code: Optional[str] = None


class AssemblyRead(ORMModel):
    is_conversion: Optional[bool] = None
    doc_title: Optional[str] = None
    id: int
    order_no: str
    assembly_type: str
    warehouse_id: int
    warehouse_name: Optional[str] = None
    product_material_id: int
    product_name: Optional[str] = None
    qty: float
    status: str
    total_cost: float = 0
    output_cost: float = 0
    cost_diff_amount: float = 0
    # R-0329：加工费（计入成品成本，但不属于任何组件）
    labor_cost: float = 0
    labor_note: Optional[str] = None
    posted_at: Optional[datetime] = None
    remark: Optional[str] = None
    lines: List["AssemblyLineRead"] = []


class AssemblyBottleneck(BaseModel):
    """组装「卡在哪颗料」：决定可组装台数的那一行（现有 < 每台需 × 台数）。"""
    material_id: int
    material_code: Optional[str] = None
    material_name: Optional[str] = None
    need_per: float = 0
    stock: float = 0
    #: 该子件自己也是 BOM 成品（半成品）⇒ 不能现做，必须先组出中间层
    has_bom: bool = False


class AssemblyAvailabilityRow(BaseModel):
    """可组装 / 可拆解 的整机一行（单仓口径，`warehouse_id` 由入参决定）。"""
    material_id: int
    material_code: Optional[str] = None
    material_name: Optional[str] = None
    #: 拆解用：serial=一物一码（按该仓在库码数）/ quantity=数量记账（按余额）
    tracking_mode: str = "quantity"
    #: 组装=该仓按**一层直接子件**能组出的台数；拆解=该仓可拆的台数
    can_qty: int = 0
    #: 成品自身在该仓的现有数量（组装时提示「已有 N 台」，防重复组）
    in_stock: float = 0
    bottleneck: Optional[AssemblyBottleneck] = None


class AssemblyAvailability(BaseModel):
    warehouse_id: int
    assemble: List[AssemblyAvailabilityRow] = []
    disassemble: List[AssemblyAvailabilityRow] = []


class AssetCostChangeRead(ORMModel):
    """资产成本变更一行（P4：拆解重估等）。"""
    id: int
    asset_id: int
    old_cost: float
    new_cost: float
    diff: float
    source_type: str
    source_id: Optional[int] = None
    source_no: Optional[str] = None
    changed_by: Optional[int] = None
    changed_at: Optional[datetime] = None
    note: Optional[str] = None


class AssetReprintLogRead(ORMModel):
    """补打记录一行。补打**不换码**，次数异常是审计线索而非业务异常。"""
    id: int
    reprinted_at: datetime
    reprinted_by: Optional[int] = None
    note: Optional[str] = None


class AssetDocRef(BaseModel):
    """资产关联的一张单据。

    `doc_no` 是**现查**的（按 doc_type 找对应表），不是冗余存放 —— 资产表里只有
    `(doc_type, doc_id)`，单号改了这里跟着变，不会出现「台账上的单号在单据表里查无此单」。
    """
    doc_type: str
    doc_type_label: str
    doc_id: int
    doc_no: Optional[str] = None
    # 只在 wh_doc_assets 关联行上有角色（produce/deliver/consume/return）；
    # 资产自身的 inbound_doc_* 没有角色，为 None。
    role: Optional[str] = None
    role_label: Optional[str] = None
    at: Optional[datetime] = None


class AssetPeerRef(BaseModel):
    """父件 / 子件的轻量引用（组装关系：子件挂 parent_asset_id 指向成品）。"""
    id: int
    asset_code: str
    material_code_snapshot: str
    material_name: Optional[str] = None
    status: str


class AssetDetailRead(BaseModel):
    """一条实物码的完整视图（「以码为线索」查询用）。

    刻意聚合而不是让前端打 6 个接口：一条码的信息量小但**来源分散**
    （资产行 / 单据链接 / 成本史 / 补打史 / 父子件），分散取数会让「查一台机器」
    变成 6 次往返且中间态可能不一致。
    """
    asset: InventoryAssetRead
    location_name: Optional[str] = None
    customer_name: Optional[str] = None
    project_node_name: Optional[str] = None
    delivery_confirmed_by_name: Optional[str] = None
    supply_contract_no: Optional[str] = None
    inbound_purchase_contract_no: Optional[str] = None
    allocated_supply_contract_no: Optional[str] = None
    remark: Optional[str] = None
    inbound: Optional[AssetDocRef] = None
    outbound: Optional[AssetDocRef] = None
    docs: List[AssetDocRef] = []
    parent: Optional[AssetPeerRef] = None
    children: List[AssetPeerRef] = []
    cost_changes: List[AssetCostChangeRead] = []
    reprints: List[AssetReprintLogRead] = []
    # 调试历史（2026-12-15，方案 v1.6.1 §6.5 / §8.6）—— **按装配段分组**。
    # ⚠️ `None` 与 `{segments: []}` **语义不同**：前者 = 无权限（含无节点读），
    #    后者 = 有权限但该码没有调试记录。无权限者只能看到 `None`，因此无法判断
    #    「该实物是否被调试过」⇒ 不泄露。
    commissioning: Optional["AssetCommissioningRead"] = None


class AssetOwnershipParty(BaseModel):
    """归属一侧的合同最小信息（预览与调整结果共用）。

    ⚠️ 刻意**只含识别字段**（合同/客户），不含 `signed_amount` / `execution_amount` 等金额：
    本 schema 的消费方是 `warehouse:read` 的实物码归属弹窗（跨模块读），
    合同金额属供货合同域，需 `supply:read` 通过 `/supply-contracts/{id}` 查看（WP2 / H4）。
    """
    contract_id: int
    contract_no: str
    customer_id: int
    customer_name: Optional[str] = None


class AssetOwnershipPreview(BaseModel):
    """归属调整预览：改什么、成本怎么挪、清单怎么动、能不能改。"""
    asset_id: int
    asset_code: str
    status: str
    unit_cost: float
    can_change: bool
    blocked_reason: Optional[str] = None
    current: Optional[AssetOwnershipParty] = None      # None = 当前未分配
    target: Optional[AssetOwnershipParty] = None       # None = 收回未分配
    current_asset_cost_total: float = 0.0              # 原合同名下实物码成本合计
    target_asset_cost_total: float = 0.0               # 目标合同名下实物码成本合计
    old_item_planned_qty: Optional[float] = None
    old_item_reducible: Optional[float] = None
    new_item_planned_qty: Optional[float] = None
    # 固定提示，前端直接展示，避免各处自己编措辞
    amount_note: str = (
        "合同签订金额不变；本次只移动成本归集与清单数量："
        "原合同计划量 −1、目标合同计划量 +1（执行金额随之变化）。"
    )


class AssetOwnershipChange(BaseModel):
    contract_id: Optional[int] = None  # None = 收回未分配
    reason: str = Field(min_length=2, max_length=200)
