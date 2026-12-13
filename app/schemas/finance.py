"""Pydantic 数据模型（请求/响应校验与序列化）—— 包形态。

域：finance

⚠️ 本文件由审计批次 C 从 `app/schemas.py` 机械拆出，**内容逐字未改**；
新增/修改模型请改本文件，不要再去找 `app/schemas.py`（已不存在）。
"""
from .common import MAX_AMOUNT, ORMModel
from datetime import date, datetime
from pydantic import BaseModel, Field
from typing import List, Optional

# ------------------------- 收付款 -------------------------
class SupplyCollectionCreate(BaseModel):
    contract_id: Optional[int] = None
    # 单号：不接收客户端提交（批 2）——后端按 RC 模板在锁内分配
    # 对应请款（计价申请记录）：必选。下拉待选项 = 本合同计价申请中 待收款金额 > 0 的期数
    # （已全额收款的不出现）。归属明细不选时，按所选期数对应设备的「本期请款金额」占比分摊。
    pricing_apply_id: int
    supply_item_id: Optional[int] = None  # 指定收款归属的供货明细；为空则按所选期数对应设备占比分摊
    # 审计 P2-#5：由 ge=0 收紧为 gt=0 —— 原来允许 0 元收款单落库（纯垃圾数据：既不冲销
    # 任何请款、也不产生任何业务效果，只会在列表/统计里累计噪声）。已核实 seed 与全量测试
    # 均无 0 元收付款数据，收紧不影响既有流程。
    amount: float = Field(gt=0, le=MAX_AMOUNT)
    collect_date: date
    payer: Optional[str] = Field(default=None, max_length=150)
    method: Optional[str] = Field(default=None, max_length=40)
    remark: Optional[str] = None


class SupplyCollectionShareRead(ORMModel):
    """收款分摊明细（2026-10-18 落库）——本笔收款分给某台供货设备的金额。

    item_name/item_spec 是 schema-only 展示字段（ORM 无同名属性），由
    ``fill_collection_shares`` 批量回填（fill_creator 同款模式）。
    历史收款（落库前创建）无份额行 ⇒ 列表为空，前端显示「未记录分摊明细」。
    """
    supply_item_id: int
    item_name: Optional[str] = None  # 设备名称（仅展示，不落库）
    item_spec: Optional[str] = None  # 型号规格（仅展示，不落库）
    weight: Optional[float] = None   # 分摊权重快照；指定归属明细的收款为 None
    share_amount: float


class SupplyCollectionRead(ORMModel):
    id: int
    contract_id: int
    collection_no: str
    pricing_apply_id: Optional[int] = None  # 对应请款（计价申请记录）
    supply_item_id: Optional[int] = None  # 收款归属的供货明细
    amount: float
    collect_date: date
    payer: Optional[str] = None
    method: Optional[str] = None
    remark: Optional[str] = None
    created_by: Optional[int] = None  # 操作人（用户 id）
    creator: Optional[str] = None  # 创建人/操作账号（created_by 对应 username，仅展示，不落库）
    shares: List[SupplyCollectionShareRead] = []  # 分摊明细（list/create 响应回填）
    # 作废时间（R-0239）：非空 = 已业务作废。回退按 shares 逐行扣回 received_amount。
    voided_at: Optional[datetime] = None
    void_reason: Optional[str] = None  # 作废原因（0104 / R-0247；进作废簿与界面）
    voided_by: Optional[int] = None  # 作废操作人（用户 id，0104 / R-0247）


class PurchasePaymentCreate(BaseModel):
    contract_id: Optional[int] = None  # 可选；URL 路径的 cid 才是真源，handler 并不读取本字段。
    # 保留仅为向后兼容既有调用方（含历史前端/脚本仍按约定传此字段），不再强制必填。
    purchase_item_id: Optional[int] = None  # 指定付款归属的采购明细；为空则按金额比例分摊到各明细
    # 对应请款（计价申请记录）：必选。下拉待选项 = 本合同计价申请中 待付款金额 > 0 的期数
    # （已全额付款的不出现）。归属明细不选时，按所选期数对应设备的「本期请款金额」占比分摊。
    pricing_apply_id: int
    # 单号：不接收客户端提交（批 2）——后端按 PY 模板在锁内分配
    # 审计 P2-#5：同 SupplyCollectionCreate，ge=0 → gt=0（禁止 0 元付款单）。
    amount: float = Field(gt=0, le=MAX_AMOUNT)
    pay_date: date
    payee: Optional[str] = Field(default=None, max_length=150)
    method: Optional[str] = Field(default=None, max_length=40)
    remark: Optional[str] = None


class PurchasePaymentShareRead(ORMModel):
    """付款分摊明细（2026-10-18 落库）——SupplyCollectionShareRead 的采购侧对称结构。"""
    purchase_item_id: int
    item_name: Optional[str] = None  # 设备名称（仅展示，不落库）
    item_spec: Optional[str] = None  # 型号规格（仅展示，不落库）
    weight: Optional[float] = None   # 分摊权重快照；指定归属明细的付款为 None
    share_amount: float


class PurchasePaymentRead(ORMModel):
    id: int
    contract_id: int
    payment_no: str
    purchase_item_id: Optional[int] = None
    pricing_apply_id: Optional[int] = None  # 对应请款（计价申请记录）
    amount: float
    pay_date: date
    payee: Optional[str] = None
    method: Optional[str] = None
    remark: Optional[str] = None
    created_by: Optional[int] = None  # 操作人（用户 id）
    creator: Optional[str] = None  # 创建人/操作账号（created_by 对应 username，仅展示，不落库）
    shares: List[PurchasePaymentShareRead] = []  # 分摊明细（list/create 响应回填）
    # 作废时间（R-0239）：非空 = 已业务作废。回退按 shares 逐行扣回 paid_amount。
    voided_at: Optional[datetime] = None
    void_reason: Optional[str] = None  # 作废原因（0104 / R-0247；进作废簿与界面）
    voided_by: Optional[int] = None  # 作废操作人（用户 id，0104 / R-0247）
