"""Pydantic 数据模型（请求/响应校验与序列化）—— 包形态。

域：logistics

⚠️ 本文件由审计批次 C 从 `app/schemas.py` 机械拆出，**内容逐字未改**；
新增/修改模型请改本文件，不要再去找 `app/schemas.py`（已不存在）。
"""
from .common import MAX_QTY, ORMModel
from datetime import date, datetime
from pydantic import BaseModel, Field
from typing import List, Literal, Optional

class PurchaseAllocationIn(BaseModel):
    """供货下单 → 采购合同分配（走查 M-12）：每条采购明细一个下单数量。

    提交 ``purchase_allocations`` 时，各条 ``qty`` 合计必须等于供货下单数量 ``qty``；
    与旧的 ``purchase_item_id`` / ``purchase_item_ids`` 互斥。
    """
    purchase_item_id: int
    qty: float = Field(gt=0, le=MAX_QTY)


class StockSourceIn(BaseModel):
    """库存销售下单 → 我方源仓分配（走查 M-12）：每个仓库一个出库数量。"""
    warehouse_id: int
    qty: float = Field(gt=0, le=MAX_QTY)


class SupplyShipmentCreate(BaseModel):
    item_id: int
    # 单号：不接收客户端提交（批 2，Q7 选项甲）——由后端按 SO/SA 模板在锁内分配，
    # 客户端继续传 shipment_no 会被 Pydantic 静默忽略（extra='ignore' 双保险）。
    qty: float = Field(ge=0, le=MAX_QTY)
    shipment_date: date
    receiver: Optional[str] = Field(default=None, max_length=100)
    # 发货仓（v4：采购供货为空由匹配带出；库存销售 = 我方仓；到货行留空 = 继承下单）
    from_warehouse_id: Optional[int] = None
    # 目的仓：**下单行必填**（我方仓或该客户的仓；直供 = 客户仓），服务端在
    # create_shipment 里校验，漏传 400「请选择目的仓」——不再回落成发货仓。
    # 声明为 Optional 只因为到货行留空 = 继承父下单的目的仓。
    to_warehouse_id: Optional[int] = None
    # purchase = 采购供货（默认，待匹配供应商）/ stock = 库存销售（不进入匹配）
    fulfillment: Literal["purchase", "stock"] = "purchase"
    # v7 履约方式三态：pending 待定 / purchase 采购同物料 / stock 库存销售。
    # 不传时按“选了采购明细→purchase；fulfillment=stock→stock；否则 pending”推导。
    fulfillment_plan: Optional[Literal["pending", "purchase", "stock"]] = None
    # 到货行 -> 下单行（**到货必填**，服务端校验归属与剩余量）。
    # 2026-11-09 起不再接受「按单号反查」：`order_no` 只是服务端写入的展示快照，
    # 客户端传了也会被忽略（Pydantic extra='ignore'）。
    parent_shipment_id: Optional[int] = None
    # ⚠️ 必须是枚举而非自由字符串：路由层 create_shipment 用 `kind == "arrive"` 决定是否
    #    执行「到货必须关联下单单号 + 剩余未到货量」校验，用 `kind == "order"` 决定是否执行
    #    「不得超过未下单数量」校验。若放任任意字符串（如 "ORDER"/"x"），两个分支都不进，
    #    即可绕过全部业务上限校验，只落一条 shipment。故此处收紧为 Literal。
    kind: Literal["order", "arrive"] = "order"  # order=下单 / arrive=到货
    # ⚠️ 入参**没有** `order_no`：到货一律用 `parent_shipment_id`，单号由服务端从父单写入
    #    `supply_shipments.order_no` 作展示快照（2026-11-09 删除按单号反查的兼容分支）。
    remark: Optional[str] = None
    serial_numbers: Optional[str] = None  # 到货设备序列号（原始 textarea 文本，换行分隔；为 supply_shipments 真实列，保留在 model_dump 内直接落库，不要像 purchase_item_id 那样 pop 掉）
    # ↓↓↓ 以下两个字段**不落 supply_shipments 表**，仅用于「供货下单 → 采购下单」联动。
    #     create_shipment 中 model_dump() 后必须 pop 掉，
    #     否则 SupplyShipment(**data) 会抛 TypeError: invalid keyword argument。
    purchase_item_id: Optional[int] = None  # 兼容旧单明细入参；非空则联动创建采购下单
    # P3：多合同多明细联动（与 purchase_item_id 互斥；两者都给 ⇒ 400）
    # ⚠️ 旧入参语义：每条采购明细都按整单数量联动（历史行为，保留兼容）；
    #    新页面改用 purchase_allocations（逐条分配数量、合计=下单数量）。
    purchase_item_ids: Optional[List[int]] = None
    # 走查 M-12：采购合同分配（与 purchase_item_id / purchase_item_ids 互斥）
    purchase_allocations: Optional[List[PurchaseAllocationIn]] = None
    # 走查 M-12：库存销售的我方源仓分配（与 from_warehouse_id 二选一，优先分仓明细）
    stock_sources: Optional[List[StockSourceIn]] = None
    # 预计到货日期（下单时手填）。2026-10-15 起为**真实列** supply_shipments.expected_date：
    # 不论是否联动采购，该值都落供货下单自身；若选了采购明细，还会一并写入联动生成的
    # 采购单 PurchaseOrder.expected_date（两侧同源同值，见 routers/supply.py::create_shipment）。
    expected_date: Optional[date] = None


class StockArrivalCandidate(BaseModel):
    """从库存到货的候选实物码（同物料、在库、未分配）。"""
    id: int
    asset_code: str
    warehouse_id: Optional[int] = None
    warehouse_name: Optional[str] = None
    vendor_serial: Optional[str] = None
    inbound_at: Optional[datetime] = None
    unit_cost: Optional[float] = None   # 仅持 warehouse:read（或 admin）返回；合同只读为 null


class StockArrivalWarehouseOption(BaseModel):
    warehouse_id: int
    warehouse_name: Optional[str] = None
    qty: float = 0.0
    reserved: float = 0.0
    available: float = 0.0
    # 2026-12-29：该仓该物资当前移动加权均价（仅持 warehouse:read / admin 返回；合同只读为 null）
    # 同一物料不同仓可能有不同均价，选仓时需展示，避免误以为全库一个价。
    unit_cost: Optional[float] = None


class StockArrivalInfo(BaseModel):
    """从库存到货的物料信息：一物一码走选码；数量物料看各仓可用量。"""
    material_id: int
    material_name: Optional[str] = None
    tracking_mode: Optional[str] = None
    remaining: float = 0.0
    warehouses: List[StockArrivalWarehouseOption] = []


class FulfillmentPurchaseIn(BaseModel):
    """待定供货下单 → 采购同物料（定履约）：逐条采购合同数量，合计必须等于待定下单数量。"""
    purchase_allocations: List[PurchaseAllocationIn] = Field(default_factory=list)


class StockArrivalCreate(BaseModel):
    """v7 P2：从库存确认供货到货（一物一码，货已在仓，不动库存）。"""
    order_id: int                      # 供货下单行（kind=order）
    asset_ids: Optional[List[int]] = None   # 一物一码必填；数量物料不传
    qty: Optional[float] = Field(default=None, gt=0)  # 数量物料必填
    warehouse_id: int
    arrival_date: date
    remark: Optional[str] = None


class SkuConversionCreate(BaseModel):
    from_item_id: int                  # 子件（已到货）
    to_item_id: int                    # 成品
    qty: float = Field(gt=0)           # 转换套数（正整数）
    asset_ids: List[int] = Field(min_length=1)  # 子件实物码（数量 = 套数 × BOM 用量）
    warehouse_id: int
    arrival_date: date
    remark: Optional[str] = None


class SkuConversionPreview(BaseModel):
    can_convert: bool = False
    required_assets: int = 0
    reason: Optional[str] = None


class SkuConversionRead(ORMModel):
    id: int
    contract_id: int
    assembly_order_id: int
    from_item_id: int
    to_item_id: int
    from_qty: float
    to_qty: float
    from_arrival_ids: Optional[list] = None
    from_arrival_split: Optional[list] = None  # B3-04：逐张来源到货扣减明细 [[arrival_id, qty_str], ...]
    to_arrival_id: Optional[int] = None
    status: str
    created_by: Optional[int] = None
    created_at: Optional[datetime] = None
    voided_at: Optional[datetime] = None


class ShipmentStockSourceRead(ORMModel):
    """库存销售下单的分仓来源明细（走查 M-12）。"""
    warehouse_id: int
    warehouse_code: Optional[str] = None
    warehouse_name: Optional[str] = None
    qty: float


class StockSourceWarehouseOption(BaseModel):
    """下单页「我方源仓」候选（走查 M-12）：自有仓 + 该物资现有可用数量。"""
    warehouse_id: int
    warehouse_code: Optional[str] = None
    warehouse_name: Optional[str] = None
    qty: float = 0.0  # 现有可用数量（数量物料扣预留；一物一码=在库未分配件数）
    unit: Optional[str] = None
    tracking_mode: str = "quantity"


class SupplyShipmentRead(ORMModel):
    id: int
    contract_id: int
    item_id: int
    material_code: Optional[str] = None  # 关联物资编码（便于按编码追溯）
    kind: Optional[Literal["order", "arrive"]] = None  # order=下单 / arrive=到货
    shipment_no: str
    qty: float
    shipment_date: date
    expected_date: Optional[date] = None  # 预计到货日期（下单时填写；到货记录为 NULL）
    receiver: Optional[str] = None
    from_warehouse_id: Optional[int] = None
    from_warehouse_name: Optional[str] = None  # 派生：仓名（到货行留空时服务端回填下单仓名）
    # 走查 M-12：库存销售下单的分仓来源明细（单仓/历史单也会回一行）
    stock_sources: List[ShipmentStockSourceRead] = []
    to_warehouse_id: Optional[int] = None
    to_warehouse_name: Optional[str] = None  # 派生：目的仓名
    fulfillment: Optional[str] = None  # purchase / stock
    fulfillment_plan: Optional[str] = None  # v7：pending / purchase / stock
    parent_shipment_id: Optional[int] = None
    order_no: Optional[str] = None  # 到货记录对应的下单单号（展示快照；查询一律用 parent_shipment_id）
    remark: Optional[str] = None
    serial_numbers: Optional[str] = None  # 到货设备序列号（换行分隔，选填）
    created_by: Optional[int] = None  # 操作人（用户 id）
    created_at: Optional[datetime] = None
    creator: Optional[str] = None  # 下单账号（created_by 对应的用户名，仅用于展示，不落库）
    purchase_contract_no: Optional[str] = None  # 下单时选择的采购合同号（仅展示，联动来源追溯）
    # 联动采购单**已被单独编辑**时的其预计到货日期（方案 D）。非空 = 该联动采购单已成
    # 独立单据、供货侧改日期不再同步它；供货侧列表据此显示「采购侧已单独调整为 X」，
    # 让两侧分叉可见，而不是让两个各自合法的日期静默并存。只有实际分叉时才回填。
    linked_purchase_expected_date: Optional[date] = None
    # 作废时间（R-0239）：非空 = 已业务作废（行保留、号永久占位、不参与聚合与对账）。
    # order / arrive 两态共用本字段；作废 order 会连带作废它的一对一联动采购下单。
    voided_at: Optional[datetime] = None
    void_reason: Optional[str] = None  # 作废原因（0104 / R-0247；进作废簿与界面）
    voided_by: Optional[int] = None  # 作废操作人（用户 id，0104 / R-0247）
    # 0108：到货自动生成的仓库单据（派生，不落库）。前端据此显示「WI-xxx · 草稿/已过账」，
    # 而不是继续挂一个「生成」按钮 —— 那会让人以为没生成、再点一次。
    wh_doc_id: Optional[int] = None
    wh_doc_no: Optional[str] = None
    wh_doc_status: Optional[str] = None
    # v4 §3.2：到货**没有供需匹配**时为 True —— 这类到货只能记事实、记不了库存
    # （无法确定供应商仓）。不阻断保存，但必须让前端显式提示，否则就是静默错账。
    # 仅创建接口会置位；列表/详情恒为 False。
    unmatched: bool = False


class SupplyArrivalSourceRead(ORMModel):
    """供需匹配 v6：一张供货到货的**采购到货来源**（自动反推生成，只读展示）。

    替代 P4a 的「认领明细」：每行对应一张被本次反推消费的采购到货，
    ``qty_pieces`` = 被消费件数，``qty_per_snapshot`` = 每套成品对该采购件的总用量。
    纯供货（无采购来源）返回空列表，是合法形态。设计稿 §2.1 / §3。
    """
    id: int
    purchase_arrival_id: int
    purchase_contract_no: Optional[str] = None
    arrival_no: Optional[str] = None
    material_code: Optional[str] = None
    name: Optional[str] = None
    spec: Optional[str] = None
    unit: Optional[str] = None
    qty_pieces: float                              # 件
    qty_per_snapshot: float                        # 件/套


class SupplyOrderOption(BaseModel):
    """某物资的下单单号选项（含剩余未到货数量），供到货时选择对应下单。"""
    id: int                                # 下单行 id —— 到货一律按 id 关联，不再用单号字符串匹配
    shipment_no: str                       # 下单单号
    item_id: int                           # 所属物资明细
    qty: float                             # 下单数量
    arrived_qty: float = 0.0               # 该下单单号已到货数量合计
    remaining: float = 0.0                 # 剩余未到货数量 = qty - arrived_qty
    # v6：该下单是否已联动采购。True ⇒ 供货到货由采购到货自动反推，人工到货入口必须隐藏。
    linked_purchase: bool = False


class TransferRecordCreate(BaseModel):
    shipment_id: int  # 关联到货单（必选，且必须是本合同下的到货单 kind=arrive）
    contract_id: Optional[int] = None
    # 源仓必填；目的仓 = 客户仓（v4 起地址簿不再作为移交目标）
    from_warehouse_id: int
    to_warehouse_id: Optional[int] = None
    qty: float = Field(ge=0, le=MAX_QTY)
    transfer_date: date
    handler: Optional[str] = Field(default=None, max_length=100)
    remark: Optional[str] = None
    serial_numbers: Optional[str] = None  # 勾选的到货序列号子集（换行分隔，选填）


class TransferRecordRead(ORMModel):
    id: int
    transfer_no: Optional[str] = None  # 移交单号（TR- 前缀，自动生成）
    shipment_id: Optional[int] = None
    contract_id: int
    from_warehouse_id: Optional[int] = None
    from_warehouse_name: Optional[str] = None
    to_warehouse_id: Optional[int] = None
    to_warehouse_name: Optional[str] = None
    qty: float
    transfer_date: date
    handler: Optional[str] = None
    remark: Optional[str] = None
    serial_numbers: Optional[str] = None  # 移交设备序列号（勾选的到货序列号子集，换行分隔，选填）
    item_id: Optional[int] = None        # 关联到的货单所属物资（便于打印展示）
    material_code: Optional[str] = None  # 关联物资编码（便于打印展示）
    creator: Optional[str] = None        # 操作账号（username，便于打印展示）
    created_by: Optional[int] = None  # 操作人（用户 id）
    created_at: Optional[datetime] = None
    # 作废时间（R-0239）：非空 = 已业务作废。移交是本项目唯一**没有删除端点**的单据类型，
    # 作废是它唯一的撤销通道。
    voided_at: Optional[datetime] = None
    void_reason: Optional[str] = None  # 作废原因（0104 / R-0247；进作废簿与界面）
    voided_by: Optional[int] = None  # 作废操作人（用户 id，0104 / R-0247）
    # 0108：移交保存时自动生成的仓库单据（派生，不落库）；目标决定是出库单还是调拨单
    wh_doc_id: Optional[int] = None
    wh_doc_no: Optional[str] = None
    wh_doc_status: Optional[str] = None


class ArrivalForTransfer(BaseModel):
    """可供新建移交记录选择的到货单（前端据此仅展示「剩余可移交 > 0」的）。"""
    id: int
    shipment_no: str
    qty: float  # 到货数量
    transferred_qty: float  # 已移交数量（关联该到货单的移交记录 qty 之和）
    remaining: float  # 剩余可移交 = qty - transferred_qty
    material_code: Optional[str] = None  # 关联物资编码（便于识别）
    serial_numbers: Optional[str] = None  # 该到货单录入的设备序列号（换行分隔）
    to_warehouse_id: Optional[int] = None      # 到货目的仓（v4：只有目的仓=我方仓才能移交）
    to_warehouse_name: Optional[str] = None


class PurchaseOrderCreate(BaseModel):
    item_id: int
    # 下单即定收货仓（入自有仓 = 得到所有权；入客户仓 = 直发，不动我方库存）。**必填**，
    # 不设默认值：收货仓决定货权归属，猜错就是把货记到别的仓。
    deliver_to_warehouse_id: int
    # 源仓 = 供应商仓（v4；多仓时选择，到货继承）
    from_warehouse_id: Optional[int] = None
    # 单号：不接收客户端提交（批 2，Q7 选项甲）——后端按 PO 模板在锁内分配
    qty: float = Field(ge=0, le=MAX_QTY)
    order_date: date
    expected_date: Optional[date] = None
    remark: Optional[str] = None


class PurchaseOrderUpdate(BaseModel):
    """采购下单「安全字段」编辑（限定字段，不含数量与采购关联）。

    - 可改：expected_date / remark；
    - 不可改（保持 immutable）：qty / item_id / order_no / contract_id ——
      改数量的唯一路径是「删除重下」。
    - 仅写入「实际提供」的字段（``model_dump(exclude_unset=True)``），未提供的字段原样保留。
    - 联动单（supply_contract_no 非空）的 expected_date 受**双重**约束：
      不早于本单下单日期，且不得晚于对应供货单的预计到货日期
      （判据见 ``app/number_checks.linked_expected_date_guard``）。首次被单独编辑会写入
      ``expected_date_edited_at``，此后供货单改日期不再向本单同步（方案 D）。
    """
    expected_date: Optional[date] = None
    remark: Optional[str] = None


class PurchaseOrderRead(ORMModel):
    id: int
    contract_id: int
    item_id: int
    material_code: Optional[str] = None  # 关联物资编码（便于按编码追溯）
    order_no: str
    qty: float
    order_date: date
    expected_date: Optional[date] = None
    remark: Optional[str] = None
    deliver_to_warehouse_id: Optional[int] = None
    deliver_to_warehouse_name: Optional[str] = None  # 派生：仓名
    from_warehouse_id: Optional[int] = None
    from_warehouse_name: Optional[str] = None  # 派生：供应商仓名
    created_at: Optional[datetime] = None
    supply_contract_no: Optional[str] = None  # 由供货下单联动生成时记录来源供货合同号（仅展示）
    # P2a：采购下单直连供货单的外键（N:1）；手工采购单为 None。
    supply_shipment_id: Optional[int] = None
    # 联动单是否已被单独编辑过到货日期（方案 D）。非空 = 供货单改日期时不再同步过来；
    # 供货侧列表据此展示「采购侧已单独调整为 X」，让分叉可见而非静默不一致。
    expected_date_edited_at: Optional[datetime] = None
    # 该下单单号的剩余未到货量 = order.qty − Σ本单未作废采购到货（按单，不是明细级）。
    # 与 create_arrival 的按单守卫同口径，仅供到货弹窗下拉展示。
    remaining: Optional[float] = None
    created_by: Optional[int] = None  # 操作人（用户 id）
    # 作废时间（R-0239）：非空 = 已业务作废（行保留、号永久占位、不参与聚合与对账）
    voided_at: Optional[datetime] = None
    void_reason: Optional[str] = None  # 作废原因（0104 / R-0247；进作废簿与界面）
    voided_by: Optional[int] = None  # 作废操作人（用户 id，0104 / R-0247）
    creator: Optional[str] = None  # 创建人/操作账号（created_by 对应 username，仅展示，不落库）


class PurchaseCandidateItem(BaseModel):
    """按物资筛选的采购明细候选（供供货下单时选择「对应采购合同」）。

    remaining_qty（未下单量）由后端统一计算，与 number_checks.purchase_order_guard
    完全同口径，保证前端提示值与后端拦截值永不漂移。
    """
    purchase_item_id: int                  # 选中值（= PurchaseItem.id）
    contract_id: int                       # 所属采购合同 id
    contract_no: str                       # 采购合同号（展示）
    supplier_name: Optional[str] = None    # 供应商名称（展示）
    material_id: int
    material_code: Optional[str] = None
    name: str                              # 物资名（采购明细上的名称）
    spec: Optional[str] = None
    unit: str = "件"
    planned_qty: float = 0.0
    ordered_qty: float = 0.0
    remaining_qty: float = 0.0             # 未下单量 = round(planned_qty - ordered_qty, 4)
    # P3-2：金额字段（派生、不落库；服务端 Decimal 计算，前端只做展示/求和）
    unit_price: float = 0.0                # 不含税单价（采购明细）
    tax_rate: float = 0.0                  # 税率
    unit_price_with_tax: float = 0.0       # 含税单价 = r2(unit_price × (1 + tax_rate))
    converted_per_set: float = 0.0         # 折算到 1 套的含税金额（whole = 含税单价）


class PurchaseArrivalCreate(BaseModel):
    item_id: int
    # 单号：不接收客户端提交（批 2，Q7 选项甲）——后端按 AR 模板在锁内分配
    qty: float = Field(ge=0, le=MAX_QTY)
    arrival_date: date
    # 实际到仓（事实）：前端默认带出下单仓，但**必须显式提交**，允许与下单仓不同
    warehouse_id: int
    # 源仓 = 供应商仓（v4；继承下单，允许按实际改）
    from_warehouse_id: Optional[int] = None
    order_no: Optional[str] = Field(default=None, max_length=60)
    remark: Optional[str] = None
    serial_numbers: Optional[str] = None  # 由供货到货联动同步（换行分隔），选填


class PurchaseArrivalRead(ORMModel):
    id: int
    contract_id: int
    item_id: int
    material_code: Optional[str] = None  # 关联物资编码（便于按编码追溯）
    arrival_no: str
    qty: float
    # 单位 = 物料码库存单位（终局 A）；派生字段，创建/列表/作废响应统一回填。
    unit: Optional[str] = None
    arrival_date: date
    warehouse_id: Optional[int] = None
    warehouse_name: Optional[str] = None  # 派生：仓名（含所有者前缀，如「示例项目-备品备件仓」）
    from_warehouse_id: Optional[int] = None
    from_warehouse_name: Optional[str] = None  # 派生：供应商仓名
    remark: Optional[str] = None
    created_at: Optional[datetime] = None
    supply_contract_no: Optional[str] = None  # 由供货到货联动生成时记录来源供货合同号（仅展示）
    order_no: Optional[str] = None  # 对应下单单号（仅展示 / 追溯）
    # P2a：到货 → 采购下单的直接外键；过渡期（P2a）仍可能为 None，order_no 保留为快照。
    purchase_order_id: Optional[int] = None
    serial_numbers: Optional[str] = None  # 由供货到货联动同步的设备序列号（仅展示 / 追溯）
    created_by: Optional[int] = None  # 操作人（用户 id）
    # 作废时间（R-0239）：非空 = 该到货已业务作废（行保留、号永久占位、不参与聚合与对账）
    voided_at: Optional[datetime] = None
    void_reason: Optional[str] = None  # 作废原因（0104 / R-0247；进作废簿与界面）
    voided_by: Optional[int] = None  # 作废操作人（用户 id，0104 / R-0247）
    creator: Optional[str] = None  # 创建人/操作账号（created_by 对应 username，仅展示，不落库）
    # 0108：到货自动生成的仓库单据（派生，不落库），见 SupplyShipmentRead 同名字段
    wh_doc_id: Optional[int] = None
    wh_doc_no: Optional[str] = None
    wh_doc_status: Optional[str] = None


class PurchaseSignoffCreate(BaseModel):
    """采购签收（镜像 TransferRecordCreate）：关联采购到货单（必选，且必须是本合同下的到货单）。"""
    arrival_id: int
    contract_id: Optional[int] = None
    # v4：签收**不选仓**，仓继承到货目的仓（服务端回填，忽略客户端值）
    warehouse_id: Optional[int] = None
    qty: float = Field(ge=0, le=MAX_QTY)
    signoff_date: date
    handler: Optional[str] = Field(default=None, max_length=100)
    remark: Optional[str] = None
    serial_numbers: Optional[str] = None  # 勾选的到货序列号子集（换行分隔，选填）


class PurchaseSignoffRead(ORMModel):
    id: int
    signoff_no: Optional[str] = None  # 签收单号（PS- 前缀，自动生成）
    arrival_id: Optional[int] = None
    contract_id: int
    warehouse_id: Optional[int] = None
    warehouse_name: Optional[str] = None  # 派生：仓名
    qty: float
    signoff_date: date
    handler: Optional[str] = None
    remark: Optional[str] = None
    serial_numbers: Optional[str] = None  # 签收设备序列号（勾选的到货序列号子集，换行分隔，选填）
    item_id: Optional[int] = None        # 关联到货单所属物资（便于打印展示）
    material_code: Optional[str] = None  # 关联物资编码（便于打印展示）
    creator: Optional[str] = None        # 操作账号（username，便于打印展示）
    created_by: Optional[int] = None  # 操作人（用户 id）
    created_at: Optional[datetime] = None


class ArrivalForSignoff(BaseModel):
    """可供新建签收记录选择的采购到货单（前端据此仅展示「剩余可签收 > 0」的）。

    镜像 ``ArrivalForTransfer``（供货侧）：到货数量、已签收数量与剩余可签收量。
    """
    id: int
    arrival_no: str
    qty: float  # 到货数量
    signed_qty: float  # 已签收数量（关联该到货单的签收记录 qty 之和）
    remaining: float  # 剩余可签收 = qty - signed_qty
    material_code: Optional[str] = None  # 关联物资编码（便于识别）
    serial_numbers: Optional[str] = None  # 该到货单录入的设备序列号（换行分隔）
    # v4：签收不选仓，前端显示到货目的仓（只读）
    warehouse_id: Optional[int] = None
    warehouse_name: Optional[str] = None


class SerialsUpdate(BaseModel):
    """到货序列号查看/编辑（供货到货与采购到货共用）。"""
    serial_numbers: Optional[str] = None  # 空串/None = 清空


class ShipmentUpdate(BaseModel):
    """供货下单/到货记录「安全字段」编辑（限定字段，不含数量与采购关联）。

    - 可改：serial_numbers / remark / receiver / shipment_date / expected_date；
    - 不可改（保持 immutable）：qty / purchase_item_id / purchase_contract_no /
      kind / item_id / shipment_no —— 改数量或改采购关联的唯一路径是「删除重下」。
    - 不新增表/列，无 Alembic 迁移。
    - expected_date 自 2026-10-15 起为 supply_shipments 真实列，可在此编辑；
      2026-10-16 起（方案 D）：仍派生、未被单独编辑过的**联动采购单**会**同步**更新到货
      日期；已被单独编辑过的（purchase_orders.expected_date_edited_at 非空）不同步，
      供货侧列表展示「采购侧已单独调整为 X」让分叉可见。
      手工采购下单（supply_contract_no IS NULL）与无联动采购单的下单不受影响。
    """
    serial_numbers: Optional[str] = None
    remark: Optional[str] = None
    receiver: Optional[str] = Field(default=None, max_length=100)
    shipment_date: Optional[date] = None
    expected_date: Optional[date] = None
