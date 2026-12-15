"""数据模型（SQLAlchemy 2.0 声明式）—— 包形态。

域：contract

⚠️ 本文件由审计批次 C 从 `app/models.py` 机械拆出，**内容逐字未改**；
新增/修改模型请改本文件，不要再去找 `app/models.py`（已不存在）。
"""
from .base import Base, CONTRACT_STATUSES
from datetime import date, datetime, timezone
from decimal import Decimal
from sqlalchemy import Boolean, CheckConstraint, Computed, Date, DateTime, ForeignKey, Index, Integer, JSON, NUMERIC, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship
from typing import TYPE_CHECKING, List, Optional

if TYPE_CHECKING:
    # R-0320：`Mapped["Customer"]` 是字符串前向引用，运行时靠 models/__init__ 的注册顺序，
    #   静态分析看不到名字 ⇒ mypy 报 name-defined。TYPE_CHECKING 只给类型检查器看，不产生运行时导入。
    from .identity import User
    from .master import Customer, Material, Supplier

# ------------------------- 供货合同（面向甲方/客户） -------------------------
class SupplyContract(Base):
    __tablename__ = "supply_contracts"
    id: Mapped[int] = mapped_column(primary_key=True)
    # 系统自动分配（见 app/numbering_alloc.py:_NO_COLUMNS / allocate_no），前端不可填、不可改。
    # unique=True 必须保留：它是自动编号之外的最后一道兜底。
    contract_no: Mapped[str] = mapped_column(String(60), unique=True, index=True)
    # 合同外部编号（对方/甲方系统的编号）：自由填写、可空、可重复。
    # ⚠️ String(120) 必须与 schemas 的 max_length=120 同步，否则超长输入会穿透到 DB 抛 500 而非 422。
    external_no: Mapped[Optional[str]] = mapped_column(String(120), default=None, index=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("customers.id"), index=True)
    sign_date: Mapped[date] = mapped_column(Date)
    effective_date: Mapped[Optional[date]] = mapped_column(Date, default=None)
    expiry_date: Mapped[Optional[date]] = mapped_column(Date, default=None)
    status: Mapped[str] = mapped_column(String(20), default="draft")  # draft/active/completed/closed
    remark: Mapped[Optional[str]] = mapped_column(Text, default=None)
    tax_rate: Mapped[Decimal] = mapped_column(NUMERIC(6, 4, asdecimal=True), default=0.13)  # 合同税率（小数，如 0.13 表示 13%）
    # 初始签订金额基线（2026-12-14）：创建时写死，之后清单怎么调都不改它。
    # 执行金额 = 读侧按当前清单实时算（`total_amount`），两者并列才能看出变更幅度。
    signed_amount: Mapped[Decimal] = mapped_column(
        NUMERIC(18, 2, asdecimal=True), nullable=False, default=0, server_default="0"
    )
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        # P1-5 看板指纹缓存依赖「更新即刷新 updated_at」。必须用 **Python 端可调用**
        # 而非 onupdate=func.now()（SQL 表达式）：SQL 表达式会令 ORM 在 UPDATE 后把该列
        # 标记为过期（服务端生成值需回读），叠加 expire_on_commit=False 时，后续同步上下文
        # 属性访问会触发隐式 SELECT + 连接重检出，在 asyncpg + pool_pre_ping 下抛
        # MissingGreenlet → 全部 UPDATE 端点 500（2026-09-10 AC4 实测）。Python 端值在
        # flush 时已知，无回读路径，方言安全；clock 偏差在应用/DB 同机部署形态下可忽略。
        onupdate=lambda: datetime.now(timezone.utc),
    )

    __table_args__ = (
        CheckConstraint(f"status IN {CONTRACT_STATUSES}", name="ck_supply_contracts_status"),
    )

    customer: Mapped["Customer"] = relationship()
    items: Mapped[List["SupplyItem"]] = relationship(
        back_populates="contract", cascade="all, delete-orphan"
    )


class SupplyItem(Base):
    __tablename__ = "supply_items"
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        # P1-5 看板指纹缓存依赖「更新即刷新 updated_at」。必须用 **Python 端可调用**
        # 而非 onupdate=func.now()（SQL 表达式）：SQL 表达式会令 ORM 在 UPDATE 后把该列
        # 标记为过期（服务端生成值需回读），叠加 expire_on_commit=False 时，后续同步上下文
        # 属性访问会触发隐式 SELECT + 连接重检出，在 asyncpg + pool_pre_ping 下抛
        # MissingGreenlet → 全部 UPDATE 端点 500（2026-09-10 AC4 实测）。Python 端值在
        # flush 时已知，无回读路径，方言安全；clock 偏差在应用/DB 同机部署形态下可忽略。
        onupdate=lambda: datetime.now(timezone.utc),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    created_by: Mapped[Optional[int]] = mapped_column(Integer, default=None, index=True)  # 操作人（用户 id）
    contract_id: Mapped[int] = mapped_column(ForeignKey("supply_contracts.id", ondelete="CASCADE"), index=True)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id"), index=True)
    name: Mapped[str] = mapped_column(String(150))
    spec: Mapped[Optional[str]] = mapped_column(String(150), default=None)
    unit: Mapped[str] = mapped_column(String(20), default="件")
    planned_qty: Mapped[Decimal] = mapped_column(NUMERIC(14, 4, asdecimal=True), default=0)      # 合同计划数量
    unit_price: Mapped[Decimal] = mapped_column(NUMERIC(14, 2, asdecimal=True), default=0)       # 计价单价（不含税）
    tax_rate: Mapped[Decimal] = mapped_column(NUMERIC(6, 4, asdecimal=True), default=0.13)      # 税率
    delivered_qty: Mapped[Decimal] = mapped_column(NUMERIC(14, 4, asdecimal=True), default=0)    # 已下单数（原“已发”）
    arrived_qty: Mapped[Decimal] = mapped_column(NUMERIC(14, 4, asdecimal=True), default=0)       # 已到货数（P4d 起 = Σ未作废认领，仅采购来源）
    sellable_qty: Mapped[Decimal] = mapped_column(NUMERIC(14, 4, asdecimal=True), default=0, server_default="0")  # 已退役（v7 并入 arrived_qty；迁移 0037 清零，保留只读 + server_default 保旧快照可灌，见迁移 0010）
    transferred_qty: Mapped[Decimal] = mapped_column(NUMERIC(14, 4, asdecimal=True), default=0)  # 已移交数量
    remark: Mapped[Optional[str]] = mapped_column(Text, default=None)
    # 原表格行号（2026-09-13）：该明细在**源表**（外部工程设备清单 / 供货明细导入模板的
    # 「原表格行号」列）中的物理行号，1-based。用于导入后回溯「这条明细来自源表第几行」。
    # - 由 scripts/price_list_to_supply_import.py 转换时填入；手工导入可留空（None）。
    # - **可空**：手工新建明细、批量调整回导等路径没有源表行号语义，一律 None，不伪造 0。
    # - 非 FK、非业务键，仅作溯源；不参与去重键（_cate_key）与任何金额计算。
    src_row_no: Mapped[Optional[int]] = mapped_column(Integer, default=None)
    # 明细级分类快照（自由文本，**非 FK**）：由前端从本合同「分类」树（categories）选择后落快照，
    # 选中 n 级即填到 cateN，未用到的更深级恒为 NULL。
    # ⚠️ 2026-09-12「浮动层级」改造：cate5 / cate6 为本次新增，容量上限 6 由
    #    `app/cate_levels.py::MAX_CATE_LEVEL`（**单一真源**）决定。
    #    层级的遍历/判重/导入/导出**一律遍历 CATE_FIELDS**，勿再手写 cate1..cateN ——
    #    手写会在提高上限时**静默漏项**。前端 `contracts_supply.js` 有同名镜像常量。
    cate1: Mapped[Optional[str]] = mapped_column(String(80), default=None)  # 一级分类
    cate2: Mapped[Optional[str]] = mapped_column(String(80), default=None)  # 二级分类
    cate3: Mapped[Optional[str]] = mapped_column(String(80), default=None)  # 三级分类
    cate4: Mapped[Optional[str]] = mapped_column(String(80), default=None)  # 四级分类
    cate5: Mapped[Optional[str]] = mapped_column(String(80), default=None)  # 五级分类（2026-09-12 新增）
    cate6: Mapped[Optional[str]] = mapped_column(String(80), default=None)  # 六级分类（2026-09-12 新增）
    priced_qty: Mapped[Optional[Decimal]] = mapped_column(NUMERIC(14, 4, asdecimal=True), default=0)   # 已计价数量（累计，提交本次申请数量时累加）
    # 已收款金额（累计，聚合自 supply_collections；与 PurchaseItem.paid_amount 对称）。
    # ⚠️ 本列是收款累计的**单一真源**：supply_collection_guard 读它做「不超过合同/明细
    #    含税总额」校验，create_collection 收款后按「指定明细 or 按比例分摊」回写累加。
    #    除以 0 / 无明细等边界见 routers/supply.py::create_collection 的分摊实现。
    received_amount: Mapped[Decimal] = mapped_column(
        NUMERIC(14, 2, asdecimal=True), nullable=False, server_default="0", default=0
    )
    # 含税行金额（DB 生成列，2026-08-21）：单一真源，随 planned_qty/unit_price/tax_rate 自动同步
    line_amount: Mapped[Decimal] = mapped_column(
        NUMERIC(30, 2),
        Computed("round((coalesce(planned_qty,0) * coalesce(unit_price,0) * (1 + coalesce(tax_rate,0))), 2)"),
    )
    # 尾差补差（2026-08-31 A-1 形态 2）：合同总额 = round(Σ精确,2)（HALF_UP），与 Σ(行金额)
    # 的尾差 ±0.01 落库到末行（line_amount 是 GENERATED 列不可写，只能补到独立列），
    # 展示金额 = line_amount + rounding_adj，保证 Σ(明细展示) == 合同总额。
    # 由 app/rounding.py::reconcile_rounding() 在写路径维护；审计见 rounding_adjustments 表。
    rounding_adj: Mapped[Decimal] = mapped_column(
        NUMERIC(14, 2, asdecimal=True), nullable=False, server_default="0", default=0
    )
    # 软删标记（0097 / R-0232 P2-2）：NULL=在用；非 NULL=已软删（DEC-4 前提下才允许软删，
    # 触发器 trg_block_dirty_delete 兜底物理删）。读路径必须过滤（uq_*_items_dedup 已改部分唯一）。
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)

    contract: Mapped["SupplyContract"] = relationship(back_populates="items")
    material: Mapped["Material"] = relationship()

    __table_args__ = (
        # 🔴 审计 P5 A-1（2026-10-03）：判重键下沉为 DB 唯一约束（迁移 0071）。
        #   三条插入路径（逐条加 / 批量建合同 / Excel 导入）现在**口径一致**：
        #   「同合同 + 同物资 + 同分类链」为重复。
        #   ⚠️ **必须 `postgresql_nulls_not_distinct=True`**：cate1..cate6 可空，
        #      而 PG 的 UNIQUE 默认「NULL 互不相等」⇒ 两条「分类全 NULL + 同物资」
        #      的明细**都能插进去** ⇒ 与应用层判重（`cate_key` 把 None/空串视为等价）打架。
        #      该点已用回滚事务内的插入实验实证：普通 UNIQUE 会放过，NULLS NOT DISTINCT 拦下。
        #   ⚠️ 索引名与迁移 0071 逐字一致（唯一约束靠索引实现，双真源不得分叉）。
        #   ⚠️ 层级上限 = `app/cate_levels.py::MAX_CATE_LEVEL`（此处 DDL 不能 import
        #      应用代码，由 `tests/api/test_p5_concurrency_dedup.py` 钉住两处一致）。
        #   ⚠️ 0097（R-0232 P2-3）：改**部分唯一** `WHERE deleted_at IS NULL`（去重类唯一
        #      索引唯一允许加 WHERE 的场景）—— 软删行让位，「删一条明细后能重加同物资」。
        #      键列与 NULLS NOT DISTINCT 保持与 0071 逐字一致（双真源不得分叉）。
        Index(
            "uq_supply_items_dedup",
            "contract_id", "material_id",
            "cate1", "cate2", "cate3", "cate4", "cate5", "cate6",
            unique=True,
            postgresql_nulls_not_distinct=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )


class SupplyQtyAdjustment(Base):  # 供货明细调整日志（审计：数量/税率，2026-10-17 扩展税率）
    __tablename__ = "supply_qty_adjustments"
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    id: Mapped[int] = mapped_column(primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("supply_items.id", ondelete="CASCADE"), index=True)
    # ⚠️ 数量与税率**四个列均可空**：一次调整可只改数量、只改税率、或两者同改
    #    （2026-10-17「调整」弹窗两行提交）⇒ 未涉及的那个维度留 NULL，读取侧按
    #    `is not None` 判别该行是否含此维度变更，勿把 NULL 当 0 渲染。
    old_qty: Mapped[Optional[Decimal]] = mapped_column(NUMERIC(14, 4, asdecimal=True), default=None)
    new_qty: Mapped[Optional[Decimal]] = mapped_column(NUMERIC(14, 4, asdecimal=True), default=None)
    old_tax_rate: Mapped[Optional[Decimal]] = mapped_column(NUMERIC(6, 4, asdecimal=True), default=None)
    new_tax_rate: Mapped[Optional[Decimal]] = mapped_column(NUMERIC(6, 4, asdecimal=True), default=None)
    reason: Mapped[Optional[str]] = mapped_column(Text, default=None)
    adjusted_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    adjusted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    # 单向关系（User 侧不反向暴露审计日志，避免污染用户模型）。仅用于把
    # adjusted_by(id) 渲染成账号名；异步会话下读取前必须 selectinload 预加载。
    adjusted_by_user: Mapped["User"] = relationship("User")


class PricingApply(Base):  # 计价申请记录（每次提交一条历史）
    __tablename__ = "pricing_applies"
    id: Mapped[int] = mapped_column(primary_key=True)
    contract_id: Mapped[int] = mapped_column(ForeignKey("supply_contracts.id", ondelete="CASCADE"), index=True)
    period: Mapped[str] = mapped_column(String(60))              # 计价期数
    apply_date: Mapped[date] = mapped_column(Date)               # 计价日期
    count: Mapped[int] = mapped_column(Integer, default=0)       # 申请项目数
    amount_no_tax: Mapped[Decimal] = mapped_column(NUMERIC(14, 2, asdecimal=True), default=0)     # 申请金额（不含税）
    amount_with_tax: Mapped[Decimal] = mapped_column(NUMERIC(14, 2, asdecimal=True), default=0)   # 含税申请金额
    # PostgreSQL 上落为 jsonb（可索引/可查询）
    items: Mapped[Optional[list]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), default=None
    )  # 明细：[{item_id,name,spec,unit_price,qty,amount}]
    # 无具体项目请款（整笔请款）：True 表示本次计价申请不挂具体明细，只填一个含税请款金额，
    # 收款时在全合同范围内按各设备金额占比分摊（与挂明细的普通计价申请分摊口径不同）。
    is_lump_sum: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    # 作废标记（0097 / R-0232 P2-2）：单向 NULL→非空（B3 作废不复活）；预留，无端点。
    voided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    # 作废原因 / 操作人（0104 / R-0247）：作废簿要能回答「谁、为什么」（P2-6 四项里的后两项）。
    # 幂等不覆盖 —— 重复作废不得刷新这两个值（作废是终态，B3）。
    void_reason: Mapped[Optional[str]] = mapped_column(String(200), default=None)
    voided_by: Mapped[Optional[int]] = mapped_column(Integer, default=None)
    created_by: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        # P1-5 看板指纹缓存依赖「更新即刷新 updated_at」。必须用 **Python 端可调用**
        # 而非 onupdate=func.now()（SQL 表达式）：SQL 表达式会令 ORM 在 UPDATE 后把该列
        # 标记为过期（服务端生成值需回读），叠加 expire_on_commit=False 时，后续同步上下文
        # 属性访问会触发隐式 SELECT + 连接重检出，在 asyncpg + pool_pre_ping 下抛
        # MissingGreenlet → 全部 UPDATE 端点 500（2026-09-10 AC4 实测）。Python 端值在
        # flush 时已知，无回读路径，方言安全；clock 偏差在应用/DB 同机部署形态下可忽略。
        onupdate=lambda: datetime.now(timezone.utc),
    )

    __table_args__ = (
        # 列表主查询：WHERE contract_id=? ORDER BY id DESC（迁移 0020）
        Index("ix_pricing_applies_contract_id_id", "contract_id", "id"),
        # 🔴 审计 P5 A-2（2026-10-03）：期数唯一性下沉为 DB 唯一约束（迁移 0071）。
        #   应用层是**先查后插** ⇒ 并发可插重复期数。period 是 NOT NULL ⇒ 普通 UNIQUE。
        #   ⚠️ 索引名与迁移 0071 逐字一致。
        Index("uq_pricing_applies_period", "contract_id", "period", unique=True),
    )


class SupplyPricingDeduction(Base):
    """普通计价申请对「无具体项目请款」的抵扣记录（2026-10-18，R-0203）。

    净额入账口径（用户拍板）：已请款 = Σ普通(含税 − 本笔抵扣) + Σ无项目全额。
    本表记录「哪笔普通申请、核销了哪笔无项目请款、多少金额」：
    提交时按 FIFO 把本次抵扣额分配到无项目请款（id 升序消化，可跨多笔，
    Σ == 本次抵扣额，由校验 0 ≤ d ≤ 待抵扣池 保证可分完）。

    ⚠️ 两个 FK 同指 ``pricing_applies``：``pricing_apply_id`` 是**抵扣方**
       （普通计价申请，is_lump_sum=false），``lump_pricing_apply_id`` 是
       **被核销方**（无项目请款，is_lump_sum=true）。刻意不建 relationship
       （同表双外键下 ORM 会有歧义，本功能也只走显式查询）。
    ⚠️ 计价申请无删除端点（只增不改）⇒ 本表无需设计回滚路径；
       合同删除时两级 CASCADE 随之清空。
    """

    __tablename__ = "supply_pricing_deductions"
    id: Mapped[int] = mapped_column(primary_key=True)
    # ⚠️ FK 显式命名且与迁移 0087 逐字一致（对象差分守卫口径；PG 默认名会Diff）
    pricing_apply_id: Mapped[int] = mapped_column(
        ForeignKey("pricing_applies.id", name="fk_supply_pricing_deductions_pricing_apply_id", ondelete="CASCADE"), index=True
    )
    lump_pricing_apply_id: Mapped[int] = mapped_column(
        ForeignKey("pricing_applies.id", name="fk_supply_pricing_deductions_lump_pricing_apply_id", ondelete="CASCADE"), index=True
    )
    amount: Mapped[Decimal] = mapped_column(NUMERIC(14, 2, asdecimal=True), default=0)  # 本行核销金额（含税）
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        # 同 PricingApply：Python 端可调用值，避免 asyncpg 下 MissingGreenlet
        onupdate=lambda: datetime.now(timezone.utc),
    )


# ------------------------- 采购合同（面向供应商） -------------------------
class PurchaseContract(Base):
    __tablename__ = "purchase_contracts"
    id: Mapped[int] = mapped_column(primary_key=True)
    # 系统自动分配（见 app/numbering_alloc.py:_NO_COLUMNS / allocate_no），前端不可填、不可改。
    # unique=True 必须保留：它是自动编号之外的最后一道兜底。
    contract_no: Mapped[str] = mapped_column(String(60), unique=True, index=True)
    # 合同外部编号（对方/供应商系统的编号）：自由填写、可空、可重复。
    # ⚠️ String(120) 必须与 schemas 的 max_length=120 同步，否则超长输入会穿透到 DB 抛 500 而非 422。
    external_no: Mapped[Optional[str]] = mapped_column(String(120), default=None, index=True)
    supplier_id: Mapped[int] = mapped_column(ForeignKey("suppliers.id"), index=True)
    sign_date: Mapped[date] = mapped_column(Date)
    status: Mapped[str] = mapped_column(String(20), default="draft")  # draft/active/completed/closed
    remark: Mapped[Optional[str]] = mapped_column(Text, default=None)
    tax_rate: Mapped[Decimal] = mapped_column(NUMERIC(6, 4, asdecimal=True), default=0.13)  # 合同税率（小数，如 0.13 表示 13%）
    # 初始签订金额基线（2026-12-14）：创建时写死，之后清单怎么调都不改它。
    # 执行金额 = 读侧按当前清单实时算（`total_amount`），两者并列才能看出变更幅度。
    signed_amount: Mapped[Decimal] = mapped_column(
        NUMERIC(18, 2, asdecimal=True), nullable=False, default=0, server_default="0"
    )
    created_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        # P1-5 看板指纹缓存依赖「更新即刷新 updated_at」。必须用 **Python 端可调用**
        # 而非 onupdate=func.now()（SQL 表达式）：SQL 表达式会令 ORM 在 UPDATE 后把该列
        # 标记为过期（服务端生成值需回读），叠加 expire_on_commit=False 时，后续同步上下文
        # 属性访问会触发隐式 SELECT + 连接重检出，在 asyncpg + pool_pre_ping 下抛
        # MissingGreenlet → 全部 UPDATE 端点 500（2026-09-10 AC4 实测）。Python 端值在
        # flush 时已知，无回读路径，方言安全；clock 偏差在应用/DB 同机部署形态下可忽略。
        onupdate=lambda: datetime.now(timezone.utc),
    )

    __table_args__ = (
        CheckConstraint(f"status IN {CONTRACT_STATUSES}", name="ck_purchase_contracts_status"),
    )

    supplier: Mapped["Supplier"] = relationship()
    items: Mapped[List["PurchaseItem"]] = relationship(
        back_populates="contract", cascade="all, delete-orphan"
    )


class PurchaseItem(Base):
    __tablename__ = "purchase_items"
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        # P1-5 看板指纹缓存依赖「更新即刷新 updated_at」。必须用 **Python 端可调用**
        # 而非 onupdate=func.now()（SQL 表达式）：SQL 表达式会令 ORM 在 UPDATE 后把该列
        # 标记为过期（服务端生成值需回读），叠加 expire_on_commit=False 时，后续同步上下文
        # 属性访问会触发隐式 SELECT + 连接重检出，在 asyncpg + pool_pre_ping 下抛
        # MissingGreenlet → 全部 UPDATE 端点 500（2026-09-10 AC4 实测）。Python 端值在
        # flush 时已知，无回读路径，方言安全；clock 偏差在应用/DB 同机部署形态下可忽略。
        onupdate=lambda: datetime.now(timezone.utc),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    created_by: Mapped[Optional[int]] = mapped_column(Integer, default=None, index=True)  # 操作人（用户 id）
    contract_id: Mapped[int] = mapped_column(ForeignKey("purchase_contracts.id", ondelete="CASCADE"), index=True)
    material_id: Mapped[int] = mapped_column(ForeignKey("materials.id"), index=True)
    name: Mapped[str] = mapped_column(String(150))
    spec: Mapped[Optional[str]] = mapped_column(String(150), default=None)
    # 单位 = **物料码的库存单位**（2026-12-13 终局 A）：不再有「采购单位」第二口径，
    # 写入时由路由按 `materials.unit` 校验，历史行已核对全部一致。
    unit: Mapped[str] = mapped_column(String(20), default="件")
    planned_qty: Mapped[Decimal] = mapped_column(NUMERIC(14, 4, asdecimal=True), default=0)    # 合同计划数量
    unit_price: Mapped[Decimal] = mapped_column(NUMERIC(14, 2, asdecimal=True), default=0)     # 采购单价（不含税）
    tax_rate: Mapped[Decimal] = mapped_column(NUMERIC(6, 4, asdecimal=True), default=0.13)
    ordered_qty: Mapped[Decimal] = mapped_column(NUMERIC(14, 4, asdecimal=True), default=0)    # 已下单数
    arrived_qty: Mapped[Decimal] = mapped_column(NUMERIC(14, 4, asdecimal=True), default=0)    # 已到货数
    paid_amount: Mapped[Decimal] = mapped_column(NUMERIC(14, 2, asdecimal=True), default=0)    # 已付款金额（聚合）
    priced_qty: Mapped[Optional[Decimal]] = mapped_column(NUMERIC(14, 4, asdecimal=True), default=0)   # 已计价数量（累计，提交本次申请数量时累加）
    remark: Mapped[Optional[str]] = mapped_column(Text, default=None)
    # 含税行金额（DB 生成列，2026-08-21）：单一真源，随 planned_qty/unit_price/tax_rate 自动同步
    line_amount: Mapped[Decimal] = mapped_column(
        NUMERIC(30, 2),
        Computed("round((coalesce(planned_qty,0) * coalesce(unit_price,0) * (1 + coalesce(tax_rate,0))), 2)"),
    )
    # 尾差补差（2026-08-31 A-1 形态 2）：与 SupplyItem.rounding_adj 同语义，见其注释。
    rounding_adj: Mapped[Decimal] = mapped_column(
        NUMERIC(14, 2, asdecimal=True), nullable=False, server_default="0", default=0
    )
    # 软删标记（0097 / R-0232 P2-2）：与 SupplyItem.deleted_at 同语义。
    deleted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    # ⚠️ 采购明细**刻意不含** cate1~cate4：采购合同已取消物资四级分类
    #    （见 docs/system_design_purchase_cate_removal.md）。物理列由迁移 0047 删除。
    #    供货明细 SupplyItem.cate1~cateN **保留并已扩到 6 级**（明细快照，2026-09-12 浮动层级改造，
    #    见 app/cate_levels.py），不要照搬本处改动。
    #    物资 Material.cate1~4 已于 2026-09-12 移除（2026-09-01 改造的历史遗留，见 models/master.py）。

    contract: Mapped["PurchaseContract"] = relationship(back_populates="items")
    material: Mapped["Material"] = relationship()

    __table_args__ = (
        # 🔴 审计 P5 A-1：判重键下沉为 DB 唯一约束（迁移 0071）。
        #   ⚠️ 本表**刻意不含分类列**（采购已取消四级分类，见上方注释）⇒ 键只有两列，
        #      且全非空 ⇒ 普通 UNIQUE 即可（不需要 NULLS NOT DISTINCT）。
        #   ⚠️ 索引名与迁移 0071 逐字一致。
        Index(
            "uq_purchase_items_dedup",
            "contract_id", "material_id",
            unique=True,
            postgresql_where=text("deleted_at IS NULL"),
        ),
    )


class PurchaseQtyAdjustment(Base):  # 采购明细调整日志（审计：数量/税率，2026-10-17 扩展税率）
    __tablename__ = "purchase_qty_adjustments"
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    id: Mapped[int] = mapped_column(primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("purchase_items.id", ondelete="CASCADE"), index=True)
    # 与 SupplyQtyAdjustment 同口径：数量/税率四列均可空，未涉及的维度留 NULL
    # （2026-10-17「调整」弹窗两行提交；读取侧按 `is not None` 判别，勿当 0）。
    old_qty: Mapped[Optional[Decimal]] = mapped_column(NUMERIC(14, 4, asdecimal=True), default=None)
    new_qty: Mapped[Optional[Decimal]] = mapped_column(NUMERIC(14, 4, asdecimal=True), default=None)
    old_tax_rate: Mapped[Optional[Decimal]] = mapped_column(NUMERIC(6, 4, asdecimal=True), default=None)
    new_tax_rate: Mapped[Optional[Decimal]] = mapped_column(NUMERIC(6, 4, asdecimal=True), default=None)
    reason: Mapped[Optional[str]] = mapped_column(Text, default=None)
    adjusted_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    adjusted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    # 与 SupplyQtyAdjustment.adjusted_by_user 同口径的单向关系，两侧保持一致。
    adjusted_by_user: Mapped["User"] = relationship("User")


class PurchasePricingApply(Base):  # 采购计价申请记录（每次提交一条历史）
    __tablename__ = "purchase_pricing_applies"
    id: Mapped[int] = mapped_column(primary_key=True)
    contract_id: Mapped[int] = mapped_column(ForeignKey("purchase_contracts.id", ondelete="CASCADE"), index=True)
    period: Mapped[str] = mapped_column(String(60))              # 计价期数
    apply_date: Mapped[date] = mapped_column(Date)               # 计价日期
    count: Mapped[int] = mapped_column(Integer, default=0)       # 申请项目数
    amount_no_tax: Mapped[Decimal] = mapped_column(NUMERIC(14, 2, asdecimal=True), default=0)     # 申请金额（不含税）
    amount_with_tax: Mapped[Decimal] = mapped_column(NUMERIC(14, 2, asdecimal=True), default=0)   # 含税申请金额
    # PostgreSQL 上落为 jsonb（可索引/可查询）
    items: Mapped[Optional[list]] = mapped_column(
        JSON().with_variant(JSONB(), "postgresql"), default=None
    )      # 明细：[{item_id,name,spec,unit_price,qty,amount}]
    # 无具体项目请款（整笔请款）：True 表示本次计价申请不挂具体明细，只填一个含税请款金额，
    # 付款时在全合同范围内按各设备金额占比分摊（与挂明细的普通计价申请分摊口径不同）。
    is_lump_sum: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    # 作废标记（0097 / R-0232 P2-2）：单向 NULL→非空（B3 作废不复活）；预留，无端点。
    voided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    # 作废原因 / 操作人（0104 / R-0247）：作废簿要能回答「谁、为什么」（P2-6 四项里的后两项）。
    # 幂等不覆盖 —— 重复作废不得刷新这两个值（作废是终态，B3）。
    void_reason: Mapped[Optional[str]] = mapped_column(String(200), default=None)
    voided_by: Mapped[Optional[int]] = mapped_column(Integer, default=None)
    created_by: Mapped[Optional[int]] = mapped_column(ForeignKey("users.id"), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        # P1-5 看板指纹缓存依赖「更新即刷新 updated_at」。必须用 **Python 端可调用**
        # 而非 onupdate=func.now()（SQL 表达式）：SQL 表达式会令 ORM 在 UPDATE 后把该列
        # 标记为过期（服务端生成值需回读），叠加 expire_on_commit=False 时，后续同步上下文
        # 属性访问会触发隐式 SELECT + 连接重检出，在 asyncpg + pool_pre_ping 下抛
        # MissingGreenlet → 全部 UPDATE 端点 500（2026-09-10 AC4 实测）。Python 端值在
        # flush 时已知，无回读路径，方言安全；clock 偏差在应用/DB 同机部署形态下可忽略。
        onupdate=lambda: datetime.now(timezone.utc),
    )

    # 注意：PurchasePricingApply 不含 planned_qty/unit_price/tax_rate 列，行金额以 items(JSON) 存储，故不提供 line_amount 属性（避免 AttributeError）

    __table_args__ = (
        # 列表主查询：WHERE contract_id=? ORDER BY id DESC（迁移 0020）
        Index("ix_purchase_pricing_applies_contract_id_id", "contract_id", "id"),
        # 🔴 审计 P5 A-2（2026-10-03）：期数唯一性下沉为 DB 唯一约束（迁移 0071）。
        #   ⚠️ 本表是**采购侧独立的计价申请表**（与 PricingApply 不是同一张），
        #      首版迁移只覆盖了供货侧 ⇒ 采购侧的并发重复期数当时没兜住。
        #   period 是 NOT NULL ⇒ 普通 UNIQUE。索引名与迁移 0071 逐字一致。
        Index("uq_purchase_pricing_applies_period", "contract_id", "period", unique=True),
    )


class PurchasePricingDeduction(Base):
    """采购侧：普通计价申请对「无具体项目请款」的抵扣记录（R-0203）。

    与 ``SupplyPricingDeduction`` 完全对称（两张独立的采购侧表，同本项目
    一贯的「两侧对称」结构）：两个 FK 同指 ``purchase_pricing_applies``——
    ``pricing_apply_id`` 为抵扣方（普通计价申请），``lump_pricing_apply_id``
    为被核销方（无项目请款）。口径/分配/守恒规则见供货侧类 docstring。
    """

    __tablename__ = "purchase_pricing_deductions"
    id: Mapped[int] = mapped_column(primary_key=True)
    # ⚠️ FK 显式命名且与迁移 0087 逐字一致（对象差分守卫口径；PG 默认名会Diff）
    pricing_apply_id: Mapped[int] = mapped_column(
        ForeignKey("purchase_pricing_applies.id", name="fk_purchase_pricing_deductions_pricing_apply_id", ondelete="CASCADE"), index=True
    )
    lump_pricing_apply_id: Mapped[int] = mapped_column(
        ForeignKey("purchase_pricing_applies.id", name="fk_purchase_pricing_deductions_lump_pricing_apply_id", ondelete="CASCADE"), index=True
    )
    amount: Mapped[Decimal] = mapped_column(NUMERIC(14, 2, asdecimal=True), default=0)  # 本行核销金额（含税）
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=lambda: datetime.now(timezone.utc),
    )
