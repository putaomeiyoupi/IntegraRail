"""数据模型（SQLAlchemy 2.0 声明式）—— 包形态。

域：logistics

⚠️ 本文件由审计批次 C 从 `app/models.py` 机械拆出，**内容逐字未改**；
新增/修改模型请改本文件，不要再去找 `app/models.py`（已不存在）。
"""
from .base import Base, SHIPMENT_KINDS
from datetime import date, datetime, timezone
from decimal import Decimal
from sqlalchemy import CheckConstraint, Date, DateTime, ForeignKey, Index, Integer, NUMERIC, String, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from typing import Optional

# ------------------------- 物流：发货/到货/移交/下单 -------------------------
class SupplyShipment(Base):  # 供货下单 / 到货跟踪（我方 -> 甲方）
    __tablename__ = "supply_shipments"
    id: Mapped[int] = mapped_column(primary_key=True)
    contract_id: Mapped[int] = mapped_column(ForeignKey("supply_contracts.id", ondelete="CASCADE"), index=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("supply_items.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(20), default="order")  # order=下单 / arrive=到货
    # 到货行 -> 下单行（自引用）。**取代 order_no 字符串匹配**：
    # 按单号 join 时，前后空格 / 大小写差异会静默断链（旧实现 supply.py 里有 4 处这样的查询）。
    parent_shipment_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("supply_shipments.id", name="fk_ss_parent", ondelete="CASCADE"), default=None
    )
    # 发货仓：v4 起语义 = **供应商仓**（匹配行确定，到货时带出）；库存销售时 = 我方仓。
    from_warehouse_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("warehouses.id", name="fk_ss_from_warehouse", ondelete="RESTRICT"), default=None
    )
    # 目的仓（v4 新增）：供货下单必填，我方仓或该客户的仓（直供）。
    to_warehouse_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("warehouses.id", name="fk_ss_to_warehouse", ondelete="RESTRICT"), default=None
    )
    # 履约方式（v7）：pending 待定（不能到货/移交）/ purchase 采购同物料 / stock 库存销售。
    # 仅 kind=order 有值；历史行为 NULL（按只读兼容）。与旧 `fulfillment` 并存一个迁移周期。
    fulfillment_plan: Mapped[Optional[str]] = mapped_column(String(20), default=None)
    # 履约方式：purchase = 采购供货（需匹配供应商）；stock = 库存销售（货来自历史采购到货）
    fulfillment: Mapped[str] = mapped_column(
        String(20), nullable=False, default="purchase", server_default=text("'purchase'")
    )
    # 关联的供需匹配（采购供货时回填；库存销售为空）
    shipment_no: Mapped[str] = mapped_column(String(60), unique=True, index=True)
    qty: Mapped[Decimal] = mapped_column(NUMERIC(14, 4, asdecimal=True))
    shipment_date: Mapped[date] = mapped_column(Date)
    # 预计到货日期：下单时由用户填写（kind='order'）；到货记录（kind='arrive'）恒为 NULL。
    # 落库前该字段仅服务于「联动采购下单」（见 SupplyShipmentCreate.expected_date 注释）；
    # 2026-10-15 起改为真实列，供货下单列表「预计到货日期」列直接读本列。
    expected_date: Mapped[Optional[date]] = mapped_column(Date, default=None)
    receiver: Mapped[Optional[str]] = mapped_column(String(100), default=None)
    order_no: Mapped[Optional[str]] = mapped_column(String(60), default=None, index=True)  # 到货记录对应的下单单号
    remark: Mapped[Optional[str]] = mapped_column(Text, default=None)
    created_by: Mapped[Optional[int]] = mapped_column(Integer, default=None, index=True)  # 操作人（用户 id）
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
    serial_numbers: Mapped[Optional[str]] = mapped_column(Text, default=None)  # 到货设备序列号，换行分隔，选填
    # 下单时选择的采购合同号（仅展示 / 联动来源追溯，不建外键：无迁移基础设施）。
    # 由 routers/supply.py::create_shipment 在 payload.purchase_item_id 非空时，
    # 从所选采购明细反查其所属采购合同号写入；手工下单（不关联采购）则为 NULL。
    purchase_contract_no: Mapped[Optional[str]] = mapped_column(String(60), default=None, index=True)
    # 作废标记（0097 / R-0232 P2-2）：单向 NULL→非空（B3 作废不复活）。
    # 主语义=作废；附加路径=限制性物理删（未打印+空聚合）。已打印物理删由触发器拦。
    voided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)

    # 作废原因 / 操作人（0104 / R-0247）：作废簿要能回答「谁、为什么」（P2-6 四项里的后两项）。
    # 幂等不覆盖 —— 重复作废不得刷新这两个值（作废是终态，B3）。
    void_reason: Mapped[Optional[str]] = mapped_column(String(200), default=None)
    voided_by: Mapped[Optional[int]] = mapped_column(Integer, default=None)

    __table_args__ = (
        # 匹配选项热点：筛选 kind='order' 的供货下单（联动/手工匹配源），按合同分组。
        Index("ix_shipments_kind_order", "kind", "contract_id", postgresql_where="kind = 'order'"),
        # 列表主查询：WHERE contract_id=? ORDER BY id DESC（迁移 0020）
        Index("ix_supply_shipments_contract_id_id", "contract_id", "id"),
        Index("ix_ss_parent", "parent_shipment_id"),
        Index("ix_ss_from_warehouse", "from_warehouse_id"),
        Index("ix_ss_to_warehouse", "to_warehouse_id"),
        CheckConstraint(f"kind IN {SHIPMENT_KINDS}", name="ck_supply_shipments_kind"),
        # 预计到货日期不得早于下单日期（2026-10-16，第 3 层防线）。
        # 判据唯一实现在 app/number_checks.expected_date_guard（第 2 层），
        # 前端 fieldRule('date')+notBeforeField 是同一口径的即时提示（第 1 层）。
        # 这里只表达「同行两列的确定关系」——不查表、不看运行时状态，故适合下沉。
        CheckConstraint(
            "expected_date IS NULL OR expected_date >= shipment_date",
            name="ck_supply_shipments_expected_ge_shipment",
        ),
    )


class SupplyShipmentStockSource(Base):
    """库存销售下单的我方源仓分配（2026-12-28 走查 M-12 页面改造）。

    库存销售单可以指定多个我方仓、每个仓出多少：本表记录该计划（`shipment_id` 仅指
    ``kind='order'`` 行）；`qty` 合计 = 下单数量，且每行 ≤ 该仓当时可用数量。
    兼容：历史单/单仓调用若未显式给分仓明细，仍以 ``supply_shipments.from_warehouse_id``
    回填一行（qty = 下单数量）。真实出库仍在「从库存到货」时按仓确认。
    """
    __tablename__ = "supply_shipment_stock_sources"

    id: Mapped[int] = mapped_column(primary_key=True)
    shipment_id: Mapped[int] = mapped_column(
        ForeignKey("supply_shipments.id", name="fk_ssss_shipment", ondelete="CASCADE"),
        nullable=False, index=True,
    )
    warehouse_id: Mapped[int] = mapped_column(
        ForeignKey("warehouses.id", name="fk_ssss_warehouse", ondelete="RESTRICT"),
        nullable=False, index=True,
    )
    qty: Mapped[Decimal] = mapped_column(NUMERIC(14, 4), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("shipment_id", "warehouse_id", name="uq_ssss_ship_wh"),
    )


class TransferRecord(Base):  # 移交记录
    __tablename__ = "transfer_records"
    id: Mapped[int] = mapped_column(primary_key=True)
    transfer_no: Mapped[Optional[str]] = mapped_column(String(60), unique=True, index=True, default=None)  # 移交单号（TR- 前缀，系统自动生成）
    # 必须挂到某张到货单上（DEC-8 / R-0236：接口层早已必填，此处把 DB 层也收紧）
    shipment_id: Mapped[int] = mapped_column(ForeignKey("supply_shipments.id", ondelete="CASCADE"), index=True)
    contract_id: Mapped[int] = mapped_column(ForeignKey("supply_contracts.id", ondelete="CASCADE"), index=True)
    # 源仓（必填）：货从哪个仓出去（v4 起 = 我方仓）。目的仓 = 客户仓。
    from_warehouse_id: Mapped[int] = mapped_column(
        ForeignKey("warehouses.id", name="fk_tr_from_warehouse", ondelete="RESTRICT"), nullable=False
    )
    to_warehouse_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("warehouses.id", name="fk_tr_to_warehouse", ondelete="RESTRICT"), default=None
    )
    qty: Mapped[Decimal] = mapped_column(NUMERIC(14, 4, asdecimal=True))
    transfer_date: Mapped[date] = mapped_column(Date)
    handler: Mapped[Optional[str]] = mapped_column(String(100), default=None)
    remark: Mapped[Optional[str]] = mapped_column(Text, default=None)
    serial_numbers: Mapped[Optional[str]] = mapped_column(Text, default=None)  # 移交设备序列号（勾选的到货序列号子集，换行分隔，选填）
    created_by: Mapped[Optional[int]] = mapped_column(Integer, default=None, index=True)  # 操作人（用户 id）
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # 作废标记（0097 / R-0232 P2-2）：单向 NULL→非空（B3 作废不复活）；预留，无端点。
    voided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    # 作废原因 / 操作人（0104 / R-0247）：作废簿要能回答「谁、为什么」（P2-6 四项里的后两项）。
    # 幂等不覆盖 —— 重复作废不得刷新这两个值（作废是终态，B3）。
    void_reason: Mapped[Optional[str]] = mapped_column(String(200), default=None)
    voided_by: Mapped[Optional[int]] = mapped_column(Integer, default=None)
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
        Index("ix_transfer_records_contract_id_id", "contract_id", "id"),
        Index("ix_tr_from_warehouse", "from_warehouse_id"),
    )


class PurchaseArrival(Base):  # 采购到货（供应商 -> 我方）
    __tablename__ = "purchase_arrivals"
    id: Mapped[int] = mapped_column(primary_key=True)
    created_by: Mapped[Optional[int]] = mapped_column(Integer, default=None, index=True)  # 操作人（用户 id）
    contract_id: Mapped[int] = mapped_column(ForeignKey("purchase_contracts.id", ondelete="CASCADE"), index=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("purchase_items.id", ondelete="CASCADE"), index=True)
    arrival_no: Mapped[str] = mapped_column(String(60), unique=True, index=True)
    # 数量 = 物料码的库存单位（终局 A；无第二套折算口径）。
    qty: Mapped[Decimal] = mapped_column(NUMERIC(14, 4, asdecimal=True))
    arrival_date: Mapped[date] = mapped_column(Date)
    # 实际到仓（**事实**，不是下单仓的副本）：默认带出下单仓，允许供应商送错仓时如实记录。
    # 改下单仓不回写历史到货 —— 两者是「意图 vs 事实」，允许不一致。
    warehouse_id: Mapped[int] = mapped_column(
        ForeignKey("warehouses.id", name="fk_parr_warehouse", ondelete="RESTRICT"), nullable=False
    )
    # v4 新增：源仓 = 供应商仓（继承下单，允许按实际改）
    from_warehouse_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("warehouses.id", name="fk_parr_from_warehouse", ondelete="RESTRICT"), default=None
    )
    remark: Mapped[Optional[str]] = mapped_column(Text, default=None)
    # 由供货到货联动生成时记录来源供货合同号；手工采购到货则为 NULL。仅展示 / 追溯用。
    supply_contract_no: Mapped[Optional[str]] = mapped_column(String(60), default=None, index=True)
    # 联动溯源：本条采购到货由哪条供货到货（supply_shipments.id）触发写入；手工采购到货为 NULL。
    # 用于「供货到货附件 → 采购到货附件」同步（见 routers/supply.py::sync_shipment_attachments_to_purchase）。
    supply_shipment_id: Mapped[Optional[int]] = mapped_column(Integer, default=None, index=True)
    # 对应下单单号：本采购到货对应的采购下单（PurchaseOrder.order_no）。手工登记时由用户在下拉选择；
    # 到货联动生成时亦记录。仅展示 / 追溯用，可选。
    order_no: Mapped[Optional[str]] = mapped_column(String(60), default=None, index=True)
    # P2a（迁移 0005）：到货 → 采购下单的**直接外键**，取代按 order_no 字符串 join。
    # `order_no` 保留为展示快照；P2b 起判定一律走本列。手工采购到货 / 过渡期为 NULL。
    purchase_order_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("purchase_orders.id", name="fk_parr_purchase_order", ondelete="RESTRICT"),
        default=None,
    )
    # 设备序列号（由供货到货联动同步而来，换行分隔，选填）；手工采购到货为 NULL。
    serial_numbers: Mapped[Optional[str]] = mapped_column(Text, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # 作废标记（0097 / R-0232 P2-2）：单向 NULL→非空（B3 作废不复活）；预留，无端点。
    voided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    # 作废原因 / 操作人（0104 / R-0247）：作废簿要能回答「谁、为什么」（P2-6 四项里的后两项）。
    # 幂等不覆盖 —— 重复作废不得刷新这两个值（作废是终态，B3）。
    void_reason: Mapped[Optional[str]] = mapped_column(String(200), default=None)
    voided_by: Mapped[Optional[int]] = mapped_column(Integer, default=None)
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
        Index("ix_purchase_arrivals_contract_id_id", "contract_id", "id"),
        Index("ix_pa_warehouse", "warehouse_id"),
        Index("ix_parr_from_warehouse", "from_warehouse_id"),
        # P2a（迁移 0005）：按新外键反查到货（删除守卫 / 聚合）
        Index("ix_parr_purchase_order", "purchase_order_id"),
    )


class PurchaseSignoff(Base):  # 采购签收（供应商 -> 我方；供货侧 TransferRecord 的镜像）
    __tablename__ = "purchase_signoffs"
    id: Mapped[int] = mapped_column(primary_key=True)
    signoff_no: Mapped[Optional[str]] = mapped_column(String(60), unique=True, index=True, default=None)  # 签收单号（PS- 前缀，系统自动生成）
    # 必须挂到某张采购到货单上（DEC-8 / R-0236，同 TransferRecord.shipment_id）
    arrival_id: Mapped[int] = mapped_column(ForeignKey("purchase_arrivals.id", ondelete="CASCADE"), index=True)
    contract_id: Mapped[int] = mapped_column(ForeignKey("purchase_contracts.id", ondelete="CASCADE"), index=True)
    # 签收发生在哪个仓（入仓签收）。直发（入客户仓）我方未收货，不生成签收单。
    warehouse_id: Mapped[int] = mapped_column(
        ForeignKey("warehouses.id", name="fk_pso_warehouse", ondelete="RESTRICT"), nullable=False
    )
    qty: Mapped[Decimal] = mapped_column(NUMERIC(14, 4, asdecimal=True))
    signoff_date: Mapped[date] = mapped_column(Date)
    handler: Mapped[Optional[str]] = mapped_column(String(100), default=None)
    remark: Mapped[Optional[str]] = mapped_column(Text, default=None)
    # 签收设备序列号（勾选的到货序列号子集，换行分隔，选填）——同 TransferRecord.serial_numbers
    serial_numbers: Mapped[Optional[str]] = mapped_column(Text, default=None)
    created_by: Mapped[Optional[int]] = mapped_column(Integer, default=None, index=True)  # 操作人（用户 id）
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # updated_at 的 onupdate 必须是 Python 端可调用值（P1-5 看板指纹缓存；理由同 TransferRecord 上的长注释）
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    __table_args__ = (
        # 列表主查询：WHERE contract_id=? ORDER BY id DESC（同 TransferRecord / PurchaseArrival）
        Index("ix_purchase_signoffs_contract_id_id", "contract_id", "id"),
        Index("ix_pso_warehouse", "warehouse_id"),
    )


class PurchaseOrder(Base):  # 采购下单
    __tablename__ = "purchase_orders"
    id: Mapped[int] = mapped_column(primary_key=True)
    created_by: Mapped[Optional[int]] = mapped_column(Integer, default=None, index=True)  # 操作人（用户 id）
    contract_id: Mapped[int] = mapped_column(ForeignKey("purchase_contracts.id", ondelete="CASCADE"), index=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("purchase_items.id", ondelete="CASCADE"), index=True)
    # 下单即定收货仓（入自有仓 = 得到所有权；入客户仓 = 直发，不动我方库存）。
    # 不允许「待定」：到货只是执行，不能替下单决定货权归属。
    deliver_to_warehouse_id: Mapped[int] = mapped_column(
        ForeignKey("warehouses.id", name="fk_po_deliver_to_wh", ondelete="RESTRICT"), nullable=False
    )
    # v4 新增：源仓 = **供应商仓**（多仓时下单选择；到货继承，允许按实际改）
    from_warehouse_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("warehouses.id", name="fk_po_from_wh", ondelete="RESTRICT"), default=None
    )
    order_no: Mapped[str] = mapped_column(String(60), unique=True, index=True)
    qty: Mapped[Decimal] = mapped_column(NUMERIC(14, 4, asdecimal=True))
    order_date: Mapped[date] = mapped_column(Date)
    expected_date: Mapped[Optional[date]] = mapped_column(Date, default=None)
    remark: Mapped[Optional[str]] = mapped_column(Text, default=None)
    # 由供货下单联动生成时记录来源供货合同号；手工采购下单则为 NULL。仅展示 / 追溯用。
    supply_contract_no: Mapped[Optional[str]] = mapped_column(String(60), default=None, index=True)
    # P2a（迁移 0005）：采购下单 → 供货下单（supply_shipments.id）的**直接外键**（N:1）。
    # `supply_contract_no` 降级为展示；P2b 起判定一律走 `supply_shipment_id IS NOT NULL`。
    # 手工采购下单 / 过渡期为 NULL。RESTRICT：删供货单前必须先删联动采购单。
    supply_shipment_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("supply_shipments.id", name="fk_po_supply_shipment", ondelete="RESTRICT"),
        default=None,
    )
    # 预计到货日期**最后一次被单独编辑**的时间；NULL = 从未单独编辑，即该值仍是供货单的
    # 派生值（方案 D，2026-10-16 / 迁移 0082）。供货单改日期时据此决定是否同步过来。
    # 必须显式记账而不能比较两侧日期是否相等：改完又改回原值时两者相等，
    # 但语义上「已被单独编辑」，对「是否同步」的答案相反。
    expected_date_edited_at: Mapped[Optional[datetime]] = mapped_column(
        DateTime(timezone=True), default=None,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # 作废标记（0097 / R-0232 P2-2）：单向 NULL→非空（B3 作废不复活）。
    # 主语义=作废；附加路径=限制性物理删（未打印+空聚合）。已打印物理删由触发器拦。
    voided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    # 作废原因 / 操作人（0104 / R-0247）：作废簿要能回答「谁、为什么」（P2-6 四项里的后两项）。
    # 幂等不覆盖 —— 重复作废不得刷新这两个值（作废是终态，B3）。
    void_reason: Mapped[Optional[str]] = mapped_column(String(200), default=None)
    voided_by: Mapped[Optional[int]] = mapped_column(Integer, default=None)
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
        # 匹配选项热点：筛选手工采购下单（supply_contract_no IS NULL），按合同分组。
        Index("ix_po_contract_no_null", "contract_id", postgresql_where="supply_contract_no IS NULL"),
        # 列表主查询：WHERE contract_id=? ORDER BY id DESC（迁移 0020）
        Index("ix_purchase_orders_contract_id_id", "contract_id", "id"),
        Index("ix_po_deliver_to_wh", "deliver_to_warehouse_id"),
        Index("ix_po_from_wh", "from_warehouse_id"),
        # P2a（迁移 0005）：按新外键反查联动采购单（供货删单守卫 / 看板）
        Index("ix_po_supply_shipment", "supply_shipment_id"),
        # 预计到货日期不得早于下单日期（2026-10-16，第 3 层防线）。同 SupplyShipment 上的同名约束，
        # 判据见 app/number_checks.expected_date_guard 与 docs/validation_cross_end_convention.md
        CheckConstraint(
            "expected_date IS NULL OR expected_date >= order_date",
            name="ck_purchase_orders_expected_ge_order",
        ),
    )


class ShipmentNoSeq(Base):  # 单号分配互斥锁表：按前缀（SO/SA/TR/PO）串行化自动编号
    """单号分配的**按前缀互斥锁载体**（并非"发号器"，请勿误读）。

    实际编号仍由 numbering_alloc.allocate_no 的「实时扫描已用号 -> 取最小未用正整数」算法得出
    （这是回收语义所必需的：删除单据后其号必须能被复用）。本表只承担一件事——
    在扫描之前，用一条 `INSERT ... ON CONFLICT (prefix) DO UPDATE SET last_value = 自己`
    对该 prefix 行加排他行锁，锁一直持有到 create_shipment 的唯一 commit()，
    从而消除「两个并发请求算出同一个最小未用号」的 TOCTOU 竞态。

    ⚠️ `last_value` **恒为 0，不递增、不参与任何编号计算**，仅作为锁行的载荷存在。
       若后人想改用它做单调序列，请先阅读 docs/system_design_followups.md §1.2
       ——DB 序列方案会丢失回收语义、且与用户手工填入的 PO-xxx 号段冲突，已被明确否决。

    行按需惰性创建（首次分配该前缀时由 upsert 产生），无需 seed、无需初始化脚本。
    """

    __tablename__ = "shipment_no_seq"
    # prefix 在批 1（模板化取号）起承载「scope 锁键」= 模板渲染静态段（可能含合同号与
    # 日期段），最坏长度超过旧 String(20)，加宽至 200（与迁移 0025 一致）。
    prefix: Mapped[str] = mapped_column(String(200), primary_key=True)
    last_value: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


# ---------------- 供需匹配 v6：采购到货 → 供货到货的来源关系 ----------------
# ⚠️ v6 起「认领」概念取消：原 SupplyArrivalClaim / SupplyArrivalClaimLine 两表
#    随迁移 0012 删除，归属与守恒改由下方 SupplyArrivalSource 承担（设计稿 §2）。
class SupplyArrivalSource(Base):
    """一张供货到货可由多张采购到货凑套 ⇒ N:M 来源表（设计稿 §2.1）。

    - `qty_pieces` 单位 = 件（本张采购到货被本次反推消费的量）；
    - `qty_per_snapshot` = 每 1 套成品需该采购件的**总用量**
      （跨层沿 BOM 路径累乘、菱形按各路径求和，口径 A，见设计稿 §11）；
    - 守恒由应用层「先查后拦」承担，本表只承载事实，不加延迟约束触发器。

    ⚠️ FK / CHECK / UNIQUE / INDEX 名称须与迁移 0011 逐字一致
    （对象差分守卫会抓命名漂移）。
    """
    __tablename__ = "supply_arrival_sources"
    __table_args__ = (
        UniqueConstraint("supply_shipment_id", "purchase_arrival_id", name="uq_sas_ship_arrival"),
        CheckConstraint("qty_pieces > 0", name="ck_sas_qty_pieces_positive"),
        CheckConstraint("qty_per_snapshot > 0", name="ck_sas_qty_per_positive"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    supply_shipment_id: Mapped[int] = mapped_column(
        ForeignKey("supply_shipments.id", name="fk_sas_shipment", ondelete="CASCADE")
    )
    purchase_arrival_id: Mapped[int] = mapped_column(
        ForeignKey("purchase_arrivals.id", name="fk_sas_purchase_arrival", ondelete="RESTRICT")
    )
    qty_pieces: Mapped[Decimal] = mapped_column(NUMERIC(14, 4, asdecimal=True), nullable=False)
    qty_per_snapshot: Mapped[Decimal] = mapped_column(NUMERIC(14, 4, asdecimal=True), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


Index("ix_sas_purchase_arrival", SupplyArrivalSource.purchase_arrival_id)

class SupplySkuConversion(Base):
    """同合同 SKU 转换（v7 P4）：散件到货 → 成品到货的唯一例外。"""
    __tablename__ = "supply_sku_conversions"

    id: Mapped[int] = mapped_column(primary_key=True)
    contract_id: Mapped[int] = mapped_column(
        ForeignKey("supply_contracts.id", name="fk_sku_conv_contract", ondelete="CASCADE"))
    assembly_order_id: Mapped[int] = mapped_column(
        ForeignKey("assembly_orders.id", name="fk_sku_conv_assembly", ondelete="RESTRICT"))
    from_item_id: Mapped[int] = mapped_column(
        ForeignKey("supply_items.id", name="fk_sku_conv_from", ondelete="RESTRICT"))
    to_item_id: Mapped[int] = mapped_column(
        ForeignKey("supply_items.id", name="fk_sku_conv_to", ondelete="RESTRICT"))
    from_qty: Mapped[Decimal] = mapped_column(NUMERIC(18, 4, asdecimal=True))
    to_qty: Mapped[Decimal] = mapped_column(NUMERIC(18, 4, asdecimal=True))
    from_arrival_ids: Mapped[Optional[list]] = mapped_column(JSONB, default=None)
    # B3-04：逐张来源到货的扣减明细 `[[arrival_id, qty_str], ...]`（作废按此逐张回补，
    #   不再把全部数量加回第一张；存量/无此列值的记录回退旧行为）
    from_arrival_split: Mapped[Optional[list]] = mapped_column(JSONB, default=None)
    to_arrival_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("supply_shipments.id", name="fk_sku_conv_arrival", ondelete="SET NULL"), default=None)
    status: Mapped[str] = mapped_column(String(20), default="completed", server_default=text("'completed'"))
    created_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_sku_conv_user", ondelete="SET NULL"), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    voided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)


Index("ix_sku_conv_contract", SupplySkuConversion.contract_id)
