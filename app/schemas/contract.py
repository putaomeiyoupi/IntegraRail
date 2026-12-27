"""Pydantic 数据模型（请求/响应校验与序列化）—— 包形态。

域：contract

⚠️ 本文件由审计批次 C 从 `app/schemas.py` 机械拆出，**内容逐字未改**；
新增/修改模型请改本文件，不要再去找 `app/schemas.py`（已不存在）。
"""
from .common import CONTRACT_STATUS, MAX_AMOUNT, MAX_QTY, MAX_TAX_RATE, ORMModel
from datetime import date, datetime
from pydantic import BaseModel, Field, field_validator, model_validator
from typing import List, Optional

from ..cate_levels import CATE_FIELDS, normalize_cate

# 分类字段归一化（空串 / 空白 / **UI 占位文本** '（未选）'… → None）—— 下方三处 field_validator 共用同一说明。
#
# ⚠️ 存在的理由（2026-09-12 实测的数据污染事故）：前端弹窗曾把下拉占位项的**文本**
# '（未选）' 当分类值提交，导致 supply_items.cate1~4 存进了这个字符串本身 ——
# 它会让判重键把它当成「有值」，与真 NULL 的同一物资**判不出重复**。
# 前端已修；此处是 API 侧的**第二道防线**（也覆盖其它客户端与 Excel 导入路径）。
# 字段列表用 *CATE_FIELDS 展开，故提高层级上限时自动跟随，无需改这里。
#
# ⚠️ 刻意写成注释而非模块级字符串常量：app/schemas/__init__.py 必须重导出子模块的
#    每一个顶层名（守卫 tests/api/test_module_package_integrity.py），而一串没人读取的
#    字符串常量只是为了放这段说明 —— 用注释即可，不制造假 API（2026-09-12 踩过）。


# ------------------------- 供货合同 -------------------------
class SupplyItemCreate(BaseModel):
    material_id: int
    name: str = Field(max_length=150)
    spec: Optional[str] = Field(default=None, max_length=150)
    unit: str = Field(default="件", max_length=20)
    planned_qty: float = Field(default=0, ge=0, le=MAX_QTY)
    unit_price: float = Field(default=0, ge=0, le=MAX_AMOUNT)
    tax_rate: float = Field(default=0.13, ge=0, le=MAX_TAX_RATE)
    # ⚠️ 刻意**不含** delivered_qty / arrived_qty：累计列只读，恒为 0 出生，
    #    仅由「下单→到货→移交」单据流原子累加（见 supply.py shipment 流程）。
    #    客户端硬传会被 Pydantic 静默忽略（extra='ignore'），不会写入 DB。
    remark: Optional[str] = None
    # 明细级分类快照（自由文本）。层级上限由 app/cate_levels.py::MAX_CATE_LEVEL 决定；
    # ⚠️ 字段声明**刻意保持显式**（不用循环生成）—— 显式可读、可被 P3 门禁扫描、且便于回溯迁移。
    cate1: Optional[str] = Field(default=None, max_length=80)  # 一级分类
    cate2: Optional[str] = Field(default=None, max_length=80)  # 二级分类
    cate3: Optional[str] = Field(default=None, max_length=80)  # 三级分类
    cate4: Optional[str] = Field(default=None, max_length=80)  # 四级分类
    cate5: Optional[str] = Field(default=None, max_length=80)  # 五级分类（2026-09-12 新增）
    cate6: Optional[str] = Field(default=None, max_length=80)  # 六级分类（2026-09-12 新增）
    # 分类值归一化 —— 说明见文件头注释
    @field_validator(*CATE_FIELDS, mode="before")
    @classmethod
    def _norm_cates(cls, v):
        return normalize_cate(v)


class SupplyItemRead(ORMModel):
    id: int
    contract_id: int
    material_id: int
    material_code: Optional[str] = None
    material_brand: Optional[str] = None
    cate1: Optional[str] = None
    cate2: Optional[str] = None
    cate3: Optional[str] = None
    cate4: Optional[str] = None
    cate5: Optional[str] = None
    cate6: Optional[str] = None
    # 分类值归一化 —— 说明见文件头注释。
    # 读侧也归一：存量的历史脏值（'（未选）'）在 API 出口即变成 None，
    # 前端/导出/小程序等所有消费方拿到的是**同一份干净语义**，不必各自再判一遍。
    @field_validator(*CATE_FIELDS, mode="before")
    @classmethod
    def _norm_cates(cls, v):
        return normalize_cate(v)
    name: str
    spec: Optional[str] = None
    unit: str
    planned_qty: float
    unit_price: float
    tax_rate: float
    delivered_qty: float
    arrived_qty: float
    sellable_qty: float = 0.0  # 已退役（v7 并入 arrived_qty；迁移 0037 清零，字段保留兼容旧快照）
    transferred_qty: float
    remark: Optional[str] = None
    # 原表格行号（2026-09-13）：源表物理行号（1-based），仅溯源展示，可空。
    src_row_no: Optional[int] = None
    priced_qty: float = 0.0  # 已计价数量（累计）
    line_amount: float = 0.0  # 计划金额(含税)
    received_amount: float = 0.0  # 已收款金额（累计，聚合自 supply_collections；迁移 0027 引入）
    created_by: Optional[int] = None  # 操作人（用户 id）
    creator: Optional[str] = None  # 创建人/操作账号（created_by 对应 username，仅展示，不落库）
    updated_at: Optional[datetime] = None  # 版本标记（乐观并发：客户端回传它做新鲜度校验）
    # 编辑边界（P3/R-0231）：draft / flowed / closed。**只能由 app/contract_rules.py 派生**，
    # 前端按它禁用控件、不得自行重算阈值（否则读侧写侧会漂移）。
    edit_state: str = "draft"


class SupplyContractCreate(BaseModel):
    # ⚠️ 刻意**不含** contract_no：合同编号由服务端 allocate_no(db,"SC") 自动分配，
    #    前端不可填、不可改。（Pydantic 默认 extra='ignore'，客户端硬传也会被静默丢弃）
    external_no: Optional[str] = Field(default=None, max_length=120)  # 合同外部编号（选填、可重复）
    customer_id: int
    sign_date: date
    effective_date: Optional[date] = None
    expiry_date: Optional[date] = None
    status: CONTRACT_STATUS = "draft"
    remark: Optional[str] = None
    tax_rate: Optional[float] = Field(default=0.13, ge=0, le=MAX_TAX_RATE)  # 合同税率不可为负（负税率会把含税总额算小）
    items: List[SupplyItemCreate] = []


class SupplyContractRead(ORMModel):
    id: int
    contract_no: str
    external_no: Optional[str] = None  # 合同外部编号（可为 null）
    customer_id: int
    customer_name: Optional[str] = None
    sign_date: date
    effective_date: Optional[date] = None
    expiry_date: Optional[date] = None
    status: str
    remark: Optional[str] = None
    tax_rate: float = 0.13
    created_by: int
    created_at: Optional[datetime] = None
    items: List[SupplyItemRead] = []
    total_amount: float = 0.0  # 执行金额(含税，按当前清单实时算)
    signed_amount: float = 0.0  # 初始签订金额(含税，创建时写死，不随清单调整变)
    # 合同级金额聚合（含税，与 total_amount 同口径）
    ordered_amount: float = 0.0   # 已下单金额 = Σ(已下单数 × 不含税单价 ×(1+税率))
    priced_amount: float = 0.0    # 已计价金额 = Σ(已计价数量 × 不含税单价 ×(1+税率))
    applied_amount: float = 0.0   # 已申请金额 = Σ普通(含税−本笔抵扣) + Σ无项目请款全额（净额入账口径，R-0203）
    received_amount: float = 0.0  # 已收款金额 = Σ 收款记录 amount（实际回款，含税）
    pending_deduct_amount: float = 0.0  # 待抵扣金额 = Σ无项目请款 − Σ已抵扣（R-0203，供提交计价申请弹窗展示）
    updated_at: Optional[datetime] = None  # 版本标记（乐观并发：客户端回传它做新鲜度校验）
    # 编辑边界（P3/R-0231）：本合同是否已有下游单据（下单/到货/收款/计价/移交/匹配）。
    # 由 contract_rules.contract_has_downstream 派生 —— 前端据此禁用「更换客户」。
    has_downstream: bool = False
    # 本合同上是否可写（后端判据 = contract_acl.effective_contract_codes 含 supply:write）。
    # 与全局码**不是**一回事：全局有码但本合同被 DENY 时为 False；全局无码但本合同被
    # GRANT 时为 True。前端据此显隐「新建/编辑/删除/下单/到货/移交…」等写入口。
    can_write: bool = False


class SupplyContractUpdate(BaseModel):
    # ⚠️ 刻意**不含** contract_no —— 「合同编号不可更改」由 schema 层保证，无需额外 guard。
    customer_id: Optional[int] = None
    sign_date: Optional[date] = None
    effective_date: Optional[date] = None
    expiry_date: Optional[date] = None
    status: Optional[CONTRACT_STATUS] = None
    remark: Optional[str] = None
    tax_rate: Optional[float] = Field(default=None, ge=0, le=MAX_TAX_RATE)  # 与 Create 同口径：不可改为负税率
    external_no: Optional[str] = Field(default=None, max_length=120)  # 外部编号录错可改（PATCH 走 exclude_unset，不传即不动）
    expected_updated_at: Optional[datetime] = None  # 乐观并发：不传=不校验（兼容老客户端与脚本）


class ContractTaxRateIn(BaseModel):
    """合同税率批量同步入参（供货 / 采购共用）。

    2026-10-28 并发审计 B4：单独一个端点只改「税率」这一维，使
    「合同头 + 全部明细」的税率变更落在**同一事务**里（一条 UPDATE + 一次尾差对账）。
    此前是前端循环 N 次 PATCH 单条明细 —— O(N²) 行锁，且中途失败会留下半套税率。
    """

    tax_rate: float = Field(ge=0, le=MAX_TAX_RATE)
    expected_updated_at: Optional[datetime] = None  # 乐观并发：不传=不校验（兼容老客户端与脚本）


class SupplyItemUpdate(BaseModel):
    expected_updated_at: Optional[datetime] = None  # 乐观并发：不传=不校验（兼容老客户端与脚本）
    # 换物资（P3-1，2026-10-29）：只允许**草稿态**明细改（有下游后换物资 = 历史单据对不上）。
    # 写侧必须重跑判重（同合同 + 同物资 + 同分类链）并把撞键翻成 409，见 supply.update_supply_item。
    material_id: Optional[int] = Field(default=None, ge=1)
    # ⚠️ 刻意**不含** delivered_qty / arrived_qty：累计列只读，禁止 PATCH 改写。
    #    此前可绕过「下单→到货」流程直接刷满已到货量，污染计价与对账基数。
    #    现在累计值只由 shipment 流程原子累加，客户端硬传会被静默忽略。
    name: Optional[str] = Field(default=None, max_length=150)
    spec: Optional[str] = Field(default=None, max_length=150)
    unit: Optional[str] = Field(default=None, max_length=20)
    planned_qty: Optional[float] = Field(default=None, ge=0, le=MAX_QTY)
    unit_price: Optional[float] = Field(default=None, ge=0, le=MAX_AMOUNT)
    tax_rate: Optional[float] = Field(default=None, ge=0, le=MAX_TAX_RATE)
    remark: Optional[str] = None
    cate1: Optional[str] = Field(default=None, max_length=80)
    cate2: Optional[str] = Field(default=None, max_length=80)
    cate3: Optional[str] = Field(default=None, max_length=80)
    cate4: Optional[str] = Field(default=None, max_length=80)
    cate5: Optional[str] = Field(default=None, max_length=80)  # 2026-09-12 新增
    cate6: Optional[str] = Field(default=None, max_length=80)  # 2026-09-12 新增
    # 分类值归一化 —— 说明见文件头注释
    @field_validator(*CATE_FIELDS, mode="before")
    @classmethod
    def _norm_cates(cls, v):
        return normalize_cate(v)


class SupplyItemImportLogItem(BaseModel):
    """供货明细导入逐行日志。"""
    row: int                              # Excel 行号（表头为第 1 行）
    material_code: Optional[str] = None   # 系统自动匹配到的物资编码（未匹配为空）
    name: Optional[str] = None
    spec: Optional[str] = None
    action: str                           # imported / duplicate / unmatched / ambiguous / bad_value
    reason: Optional[str] = None


class PricingApplyRow(BaseModel):
    item_id: int
    qty: float = Field(ge=0, le=MAX_QTY)


class PricingApplyCreate(BaseModel):
    period: str = Field(min_length=1, max_length=60)
    apply_date: date
    rows: List[PricingApplyRow]                       # 普通计价申请明细；无具体项目请款时为空
    is_lump_sum: bool = False                          # 无具体项目请款（整笔请款）：True 时不挂明细，只填含税请款金额
    amount_with_tax: Optional[float] = Field(default=None, ge=0, le=MAX_AMOUNT)  # 无具体项目请款的含税金额；is_lump_sum=True 时必填
    deduct_amount: float = Field(default=0, ge=0, le=MAX_AMOUNT)  # 本次抵扣（R-0203）：普通申请声明「本笔含税金额中核销历史无项目请款的部分」；is_lump_sum=True 时忽略


    @field_validator("period", mode="before")
    @classmethod
    def _period_stripped(cls, v):
        """B5-02：期数去首尾空白后再做非空校验（空串会占掉 uq_pricing_applies_period）。"""
        if isinstance(v, str):
            v = v.strip()
        return v


class PricingApplyRead(ORMModel):
    id: int
    contract_id: int
    period: str
    apply_date: date
    count: int = 0
    amount_no_tax: float = 0.0
    amount_with_tax: float = 0.0
    received_amount: float = 0.0  # 已收款金额
    pending_amount: float = 0.0   # 待收款金额（R-0203 净额口径）= 本笔请款额 − 已收款金额；普通申请本笔请款额 = 含税 − 本笔抵扣，无项目请款按全额
    items: Optional[list] = None
    is_lump_sum: bool = False       # 无具体项目请款标记
    created_by: Optional[int] = None
    created_at: Optional[datetime] = None
    creator: Optional[str] = None  # 提交人（created_by 对应 username，仅展示，不落库）
    customer_name: Optional[str] = None  # 客户名称（contract_id 关联的 supply_contract.customer_id 对应的 customer.name）
    # 作废时间（R-0239）：非空 = 已业务作废。回退按 items 逐行扣 priced_qty（lump_sum 无 items ⇒ 无需回退）
    voided_at: Optional[datetime] = None
    void_reason: Optional[str] = None  # 作废原因（0104 / R-0247；进作废簿与界面）
    voided_by: Optional[int] = None  # 作废操作人（用户 id，0104 / R-0247）
    # ---- 抵扣（R-0203，schema-only 展示字段，ORM 无同名属性，由 router 批量回填）----
    deducted_amount: float = 0.0    # 本笔作为抵扣方抵掉的金额（普通申请行有值；= Create.deduct_amount 落库值）
    lump_deducted_amount: float = 0.0  # 本笔作为被核销方累计被抵掉的金额（无项目请款行有值；FIFO 分配结果汇总）
    pending_deduct_amount: float = 0.0  # 合同级待抵扣余额（同一合同各行相同；提交响应带回的是「本笔提交后」的最新值）


class PricingApplyImportRow(BaseModel):
    """待回填的一行计价申请数量：明细 id + 本次申请数量。"""
    item_id: int
    qty: float


class PricingApplyImportLogItem(BaseModel):
    """计价申请 Excel 导入**解析**的逐行日志（与明细导入/批量调整同形态）。"""
    row: int                              # Excel 行号（表头为第 1 行）
    material_code: Optional[str] = None   # 表格里填的物资编码（未填为空）
    name: Optional[str] = None            # 表格里的设备名称
    spec: Optional[str] = None            # 表格里的型号规格
    qty: Optional[float] = None           # 解析出的「本次申请数量」；留空为 None
    action: str                           # will_fill / blank / not_found / ambiguous / bad_value / over_unpriced
    reason: Optional[str] = None


class PricingApplyImportResult(BaseModel):
    """计价申请 Excel 导入**解析**结果 —— 供货 / 采购两侧共用（明细结构同构）。

    ⚠️ 与明细导入 / 批量调整两个 ``*ImportResult`` 的**根本区别**：
       本接口**不写库**（``parsed`` 而非 ``imported`` / ``adjusted``）。
       它只把 Excel 里的「本次申请数量」翻译成 ``rows``，供前端回填到计价申请页的
       输入框；真正的计价申请记录仍由用户核对金额后点「提交」触发。
       因此本结果没有 ``imported_count`` 这类落库计数。

    语义要点（前端弹窗文案须与之一致，不得出现「已导入」这类措辞）：
    - ``parsed=False``：存在 匹配不到明细 / 匹配不唯一 / 数量非法 / 超过未计价数量
      任一行，此时 ``rows`` 恒为空 —— **不部分回填**（与批量调整的「全有或全无」同款，
      避免留下「一半是新值、一半是旧值」的界面状态）。
    - ``blank``：末列留空的行，视为「未编辑」，不回填（页面对该行沿用默认值 到货量−已计价量）。
      想排除某行请显式填 ``0``。
    """
    parsed: bool
    total: int                            # 参与处理的数据行数（不含表头，空行不计）
    filled: int                           # **实际**回填界面的行数（parsed=False 时恒为 0）
    blank: int                            # 末列留空、按「未编辑」跳过的行数
    not_found: int                        # 编码不在本合同 / 名称+规格匹配不到的行数
    ambiguous: int                        # 名称+规格匹配到多条明细（不唯一）的行数
    bad_value: int                        # 数量非数字 / 负数 / 超上限的行数
    over_unpriced: int                    # 数量超过该明细未计价数量（计划量−已计价）的行数
    rows: List[PricingApplyImportRow]     # 待回填行；parsed=False 时为空列表
    log: List[PricingApplyImportLogItem]


class SupplyItemImportResult(BaseModel):
    """供货明细 Excel 导入结果。

    - 导入模板**无需填写「物资编码」**；系统按「设备名称 + 型号规格」自动匹配物资库已有物资并填码。
    - imported=False 表示存在未匹配 / 匹配不唯一 / 数值非法的行，此时**不导入任何行**，
      并返回 template_b64（未匹配物资清单，base64 编码的 xlsx），供补全到物资库后重新导入。
    - imported=True 表示全部拟导入项目均能匹配到唯一物资，已执行导入。
    """
    imported: bool
    total: int                            # 参与处理的数据行数（不含表头，空行不计）
    valid: int                            # 已匹配且数据完整的可导入行数
    unmatched: int                        # 按名称+型号规格未在物资库匹配到任何物资的行数
    ambiguous: int                        # 按名称+型号规格匹配到多个物资（不唯一）的行数
    bad_value: int                        # 必填数值（计划量/单价）非法的行数
    imported_count: int                   # 实际新增明细数
    duplicate_count: int                  # 因同合同同物资已存在而跳过的行数
    skipped: int
    synced_categories: int = 0            # 本次导入同步到「分类」主数据的新增分类条数
    template_b64: Optional[str] = None    # 未匹配物资清单（base64 xlsx），仅 imported=False 且有未匹配时返回
    log: List[SupplyItemImportLogItem]


class SupplyQtyAdjustImportLogItem(BaseModel):
    """批量调整逐行日志。"""
    row: int                              # Excel 行号（表头为第 1 行）
    material_code: Optional[str] = None   # 本行物资编码（编码缺失/未匹配为空）
    name: Optional[str] = None
    spec: Optional[str] = None
    old_qty: Optional[float] = None       # 原计划数量（未匹配/缺失编码为空）
    new_qty: Optional[float] = None       # 填写的调整后数量（非法/缺失为空）
    action: str                           # adjusted / no_change / not_found / missing_code / bad_value
    reason: Optional[str] = None


class SupplyQtyAdjustImportResult(BaseModel):
    """供货明细「批量调整」导入结果（基于导出 Excel，末列追加「调整后数量」）。

    - 按「物资编码」匹配本合同已有明细；调整后数量改动 planned_qty（合同计划数量），
      并写入 supply_qty_adjustments 审计日志（reason=批量调整导入）。
    - 采用「全有或全无」：只要存在 编码缺失 / 编码不在本合同 / 调整后数量非法 任一情况，
      **不改动任何行**，返回报告列出异常；仅当所有行均有效时才执行调整。
    - 调整后数量留空的行视为「无需调整」跳过（不计为异常）。
    """
    adjusted: bool                        # 是否实际执行了调整
    total: int                            # 参与处理的数据行数（不含表头，空行不计）
    matched: int                          # 编码匹配到本合同明细的行数
    not_found: int                        # 编码在合同中不存在的行数
    missing_code: int                     # 缺少物资编码的行数
    bad_value: int                        # 调整后数量非法的行数
    below_child: int = 0                  # 调整后数量低于已发生业务量的行数
    ambiguous: int = 0                    # 物资编码匹配到多条明细（同物资多分类）的行数（B4-11）
    no_change: int                        # 调整后数量与原计划量相同/留空的跳过行数
    adjusted_count: int                   # 实际发生变更的行数
    log: List[SupplyQtyAdjustImportLogItem]


class SupplyQtyAdjustmentCreate(BaseModel):
    """供货明细调整（数量/税率，2026-10-17 起支持税率维度）。

    - ``new_qty`` / ``new_tax_rate`` **均可空**，但至少其一非空（见下方校验）；
    - 税率口径与明细列一致：**小数**（0.13 = 13%），不是百分数；
    - 与当前值相同的字段视为「无变化」，路由层只为实际发生变化的维度记审计行；
      两者都无变化时返回 400（见 routers/supply.py::adjust_supply_qty）。
    """
    new_qty: Optional[float] = Field(default=None, ge=0, le=MAX_QTY)
    new_tax_rate: Optional[float] = Field(default=None, ge=0, le=MAX_TAX_RATE)
    reason: Optional[str] = None
    expected_updated_at: Optional[datetime] = None  # 乐观并发：不传=不校验（兼容老客户端与脚本）

    @model_validator(mode="after")
    def _at_least_one_dimension(self) -> "SupplyQtyAdjustmentCreate":
        if self.new_qty is None and self.new_tax_rate is None:
            raise ValueError("new_qty 与 new_tax_rate 至少提供一个")
        return self


class SupplyQtyAdjustmentRead(ORMModel):
    id: int
    item_id: int
    # 数量/税率四列均可空：该行未涉及的维度为 None（2026-10-17 起一次调整可只改其一，
    # 读取侧按 is not None 判别，勿把 None 当 0 渲染）。
    old_qty: Optional[float] = None
    new_qty: Optional[float] = None
    old_tax_rate: Optional[float] = None
    new_tax_rate: Optional[float] = None
    reason: Optional[str] = None
    adjusted_by: int                              # 操作人 user_id（保留，向后兼容老客户端）
    # 操作人账号名：ORM 上无同名属性，由路由层从 adjusted_by_user 回填；
    # 用户被删/数据异常时为 None，前端需降级显示 adjusted_by。
    adjusted_by_username: Optional[str] = None
    adjusted_at: Optional[datetime] = None
    created_at: Optional[datetime] = None


# ------------------------- 采购合同 -------------------------
class PurchaseItemCreate(BaseModel):
    material_id: int
    name: str = Field(max_length=150)
    spec: Optional[str] = Field(default=None, max_length=150)
    unit: str = Field(default="件", max_length=20)
    planned_qty: float = Field(default=0, ge=0, le=MAX_QTY)
    unit_price: float = Field(default=0, ge=0, le=MAX_AMOUNT)
    tax_rate: float = Field(default=0.13, ge=0, le=MAX_TAX_RATE)
    remark: Optional[str] = None
    # ⚠️ 采购已取消四级分类：老客户端继续传 cate1~4 会被 Pydantic 静默丢弃（extra='ignore'），
    #    属有意为之的向后兼容，切勿改成 extra='forbid'。供货侧 SupplyItemCreate 仍保留分类字段。


class PurchaseItemRead(ORMModel):
    id: int
    contract_id: int
    material_id: int
    material_code: Optional[str] = None
    material_brand: Optional[str] = None
    name: str
    spec: Optional[str] = None
    unit: str
    planned_qty: float
    unit_price: float
    tax_rate: float
    ordered_qty: float
    arrived_qty: float
    paid_amount: float
    priced_qty: float = 0.0  # 已计价数量（累计）
    remark: Optional[str] = None
    line_amount: float = 0.0
    created_by: Optional[int] = None  # 操作人（用户 id）
    creator: Optional[str] = None  # 创建人/操作账号（created_by 对应 username，仅展示，不落库）
    updated_at: Optional[datetime] = None  # 版本标记（乐观并发：客户端回传它做新鲜度校验）
    # 编辑边界（P3/R-0231）：draft / flowed / closed，与供货侧同一派生函数。
    edit_state: str = "draft"


class PurchaseContractCreate(BaseModel):
    # ⚠️ 刻意**不含** contract_no：合同编号由服务端 allocate_no(db,"PC") 自动分配，
    #    前端不可填、不可改。（Pydantic 默认 extra='ignore'，客户端硬传也会被静默丢弃）
    external_no: Optional[str] = Field(default=None, max_length=120)  # 合同外部编号（选填、可重复）
    supplier_id: int
    sign_date: date
    status: CONTRACT_STATUS = "draft"
    remark: Optional[str] = None
    tax_rate: Optional[float] = Field(default=0.13, ge=0, le=MAX_TAX_RATE)  # 合同税率不可为负（与供货侧同口径）
    items: List[PurchaseItemCreate] = []


class PurchaseContractUpdate(BaseModel):
    # ⚠️ 刻意**不含** contract_no —— 「合同编号不可更改」由 schema 层保证，无需额外 guard。
    supplier_id: Optional[int] = None
    sign_date: Optional[date] = None
    status: Optional[CONTRACT_STATUS] = None
    remark: Optional[str] = None
    tax_rate: Optional[float] = Field(default=None, ge=0, le=MAX_TAX_RATE)  # 与 Create 同口径：不可改为负税率
    external_no: Optional[str] = Field(default=None, max_length=120)  # 外部编号录错可改（PATCH 走 exclude_unset，不传即不动）
    expected_updated_at: Optional[datetime] = None  # 乐观并发：不传=不校验（兼容老客户端与脚本）


class PurchaseItemUpdate(BaseModel):
    expected_updated_at: Optional[datetime] = None  # 乐观并发：不传=不校验（兼容老客户端与脚本）
    # 换物资（P3-1）：同供货侧，仅草稿态可改；写侧重跑「同合同同物资」判重。
    material_id: Optional[int] = Field(default=None, ge=1)
    name: Optional[str] = Field(default=None, max_length=150)
    spec: Optional[str] = Field(default=None, max_length=150)
    unit: Optional[str] = Field(default=None, max_length=20)
    planned_qty: Optional[float] = Field(default=None, ge=0, le=MAX_QTY)
    unit_price: Optional[float] = Field(default=None, ge=0, le=MAX_AMOUNT)
    tax_rate: Optional[float] = Field(default=None, ge=0, le=MAX_TAX_RATE)
    remark: Optional[str] = None
    # ⚠️ 采购已取消四级分类，此处**刻意不含** cate1~4（供货 SupplyItemUpdate 仍保留）。


class PurchaseContractRead(ORMModel):
    id: int
    contract_no: str
    external_no: Optional[str] = None  # 合同外部编号（可为 null）
    supplier_id: int
    supplier_name: Optional[str] = None
    sign_date: date
    status: str
    remark: Optional[str] = None
    tax_rate: float = 0.13
    created_by: int
    created_at: Optional[datetime] = None
    items: List[PurchaseItemRead] = []
    total_amount: float = 0.0  # 执行金额(含税，按当前清单实时算)
    signed_amount: float = 0.0  # 初始签订金额(含税，创建时写死，不随清单调整变)
    # 合同级金额聚合（含税，与 total_amount 同口径）
    ordered_amount: float = 0.0   # 已下单金额 = Σ(已下单数 × 不含税单价 ×(1+税率))
    priced_amount: float = 0.0    # 已计价金额 = Σ(已计价数量 × 不含税单价 ×(1+税率))
    applied_amount: float = 0.0   # 已申请金额 = Σ普通(含税−本笔抵扣) + Σ无项目请款全额（净额入账口径，R-0203）
    paid_amount: float = 0.0      # 已付款金额 = Σ 付款记录 amount
    pending_deduct_amount: float = 0.0  # 待抵扣金额 = Σ无项目请款 − Σ已抵扣（R-0203，供提交计价申请弹窗展示）
    updated_at: Optional[datetime] = None  # 版本标记（乐观并发：客户端回传它做新鲜度校验）
    # 编辑边界（P3/R-0231）：本合同是否已有下游单据 —— 前端据此禁用「更换供应商」。
    has_downstream: bool = False
    # 本合同上是否可写（判据同 SupplyContractRead.can_write，码为 purchase:write）。
    can_write: bool = False


class PurchaseQtyAdjustmentCreate(BaseModel):
    """采购明细调整（数量/税率）—— 与 SupplyQtyAdjustmentCreate 同口径，两侧保持一致。"""
    new_qty: Optional[float] = Field(default=None, ge=0, le=MAX_QTY)
    new_tax_rate: Optional[float] = Field(default=None, ge=0, le=MAX_TAX_RATE)
    reason: Optional[str] = None
    expected_updated_at: Optional[datetime] = None  # 乐观并发：不传=不校验（兼容老客户端与脚本）

    @model_validator(mode="after")
    def _at_least_one_dimension(self) -> "PurchaseQtyAdjustmentCreate":
        if self.new_qty is None and self.new_tax_rate is None:
            raise ValueError("new_qty 与 new_tax_rate 至少提供一个")
        return self


class PurchaseQtyAdjustmentRead(ORMModel):
    id: int
    item_id: int
    # 与 SupplyQtyAdjustmentRead 同口径：数量/税率四列均可空，未涉及的维度为 None。
    old_qty: Optional[float] = None
    new_qty: Optional[float] = None
    old_tax_rate: Optional[float] = None
    new_tax_rate: Optional[float] = None
    reason: Optional[str] = None
    adjusted_by: int                              # 操作人 user_id（保留，向后兼容老客户端）
    # 与 SupplyQtyAdjustmentRead.adjusted_by_username 同口径，两侧保持一致。
    adjusted_by_username: Optional[str] = None
    adjusted_at: Optional[datetime] = None
    created_at: Optional[datetime] = None


class PurchasePricingApplyRow(BaseModel):
    item_id: int
    qty: float = Field(ge=0, le=MAX_QTY)


class PurchasePricingApplyCreate(BaseModel):
    period: str = Field(min_length=1, max_length=60)
    apply_date: date
    rows: List[PurchasePricingApplyRow]                   # 普通计价申请明细；无具体项目请款时为空
    is_lump_sum: bool = False                          # 无具体项目请款（整笔请款）：True 时不挂明细，只填含税请款金额
    amount_with_tax: Optional[float] = Field(default=None, ge=0, le=MAX_AMOUNT)  # 无具体项目请款的含税金额；is_lump_sum=True 时必填
    deduct_amount: float = Field(default=0, ge=0, le=MAX_AMOUNT)  # 本次抵扣（R-0203）：普通申请声明「本笔含税金额中核销历史无项目请款的部分」；is_lump_sum=True 时忽略


    @field_validator("period", mode="before")
    @classmethod
    def _period_stripped(cls, v):
        """B5-02：期数去首尾空白后再做非空校验（空串会占掉 uq_pricing_applies_period）。"""
        if isinstance(v, str):
            v = v.strip()
        return v


class PurchasePricingApplyRead(ORMModel):
    id: int
    contract_id: int
    period: str
    apply_date: date
    count: int = 0
    amount_no_tax: float = 0.0
    amount_with_tax: float = 0.0
    items: Optional[list] = None
    is_lump_sum: bool = False       # 无具体项目请款标记
    received_amount: float = 0.0  # 已付款金额（按 pricing_apply_id 聚合）
    pending_amount: float = 0.0   # 待付款金额（R-0203 净额口径）= 本笔请款额 − 已付款金额；普通申请本笔请款额 = 含税 − 本笔抵扣，无项目请款按全额
    created_by: Optional[int] = None
    created_at: Optional[datetime] = None
    creator: Optional[str] = None  # 提交人（created_by 对应 username，仅展示，不落库）
    # 作废时间（R-0239）：非空 = 已业务作废。回退按 items 逐行扣 priced_qty（lump_sum 无 items ⇒ 无需回退）
    voided_at: Optional[datetime] = None
    void_reason: Optional[str] = None  # 作废原因（0104 / R-0247；进作废簿与界面）
    voided_by: Optional[int] = None  # 作废操作人（用户 id，0104 / R-0247）
    # ---- 抵扣（R-0203，schema-only 展示字段，ORM 无同名属性，由 router 批量回填）----
    deducted_amount: float = 0.0    # 本笔作为抵扣方抵掉的金额（普通申请行有值；= Create.deduct_amount 落库值）
    lump_deducted_amount: float = 0.0  # 本笔作为被核销方累计被抵掉的金额（无项目请款行有值；FIFO 分配结果汇总）
    pending_deduct_amount: float = 0.0  # 合同级待抵扣余额（同一合同各行相同；提交响应带回的是「本笔提交后」的最新值）
