"""数据模型 —— 仓库管理 · 出入库与调拨单据（R-0336 4C：从 warehouse.py 按域拆出）。

设计口径与铁律见 ``app/models/warehouse/__init__.py`` 的模块 docstring。
"""
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    NUMERIC,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from ..base import Base

# 状态常量真源 = app/constants.py（R-0333）；此处 re-export，保留既有导入路径。
from ...constants import DOC_STATUSES, STOCKTAKE_STATUSES, TRANSFER_STATUSES  # noqa: F401


# ------------------------- 枚举常量（单点定义，前端经 API 取标签） -------------------------
WAREHOUSE_TYPES: tuple = ("main", "project", "temp")          # 主仓 / 项目仓 / 临时仓
# 所有者类型 —— **唯一的所有权判据**（没有 is_owned 布尔列：self 即自有）。
# ⚠️ 库存口径一律写 `owner_type = OWNER_SELF`，禁止散落字面量 'self'（同 WAREHOUSE_TYPES 纪律）。
OWNER_TYPES: tuple = ("self", "customer", "supplier", "other")
OWNER_SELF: str = "self"
INBOUND_BIZ_TYPES: tuple = ("purchase_in", "return_in", "other_in")
OUTBOUND_BIZ_TYPES: tuple = ("project_out", "sale_out", "scrap_out", "other_out")
# 单据状态：入库/出库单 draft → posted → void；调拨单另有 shipped（在途）
# 真源 = app/constants.py（R-0333）；DOC_STATUSES / TRANSFER_STATUSES / STOCKTAKE_STATUSES
# 已在文件顶部 re-export，值逐字未变。
# v4：移动单分类与模式（`wh_transfer_orders` 升级为统一移动单）
MOVEMENT_TYPES: tuple = ("procurement", "delivery", "transfer", "return")  # return：客户退回（P3）
MOVEMENT_MODES: tuple = ("one_step", "two_step")
# 库存流水业务类型（带方向语义，落库时 qty_delta 已带符号，本列只作分类与展示）
MOVE_BIZ_TYPES: tuple = (
    "init", "in_purchase", "in_return", "in_other", "in_sale",
    "out_purchase", "out_project", "out_sale", "out_scrap", "out_other",
    "out_return",   # R-0291 P3：客户退回（客户仓扣减）
    "out_purchase_return", "in_purchase_return",  # B5-35：采购退货（自有仓扣 / 供应商仓加）
    "transfer_out", "transfer_in", "transfer_void",
    "inbound_void", "outbound_void", "stocktake_adjust",
    # 套装（BOM）组装：移交时递归耗用组件 / 产出成品（仅出现在移交事务内）。
    # `stock_moves.biz_type` 是 String(30) 且无 CHECK，故只需登记常量。
    "out_assemble", "in_assemble",
    # 2026-12-28（走查 M-15）：数量物料「待检量」检验放行 → 可用库存（stock_moves 行）。
    "inspect_release",
)



class WhInboundOrder(Base):
    """入库单（单头）。

    状态机：``draft`` →（过账）→ ``posted`` →（作废）→ ``void``。
    **只在 posted 时写库存**；void 只允许对已过账单据执行，且必须**反向冲销**
    （写相反符号的流水并回滚余额），不允许直接删除流水（append-only）。
    """
    __tablename__ = "wh_inbound_orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_no: Mapped[str] = mapped_column(String(60), nullable=False)
    warehouse_id: Mapped[int] = mapped_column(
        ForeignKey("warehouses.id", name="fk_wio_warehouse", ondelete="RESTRICT"), nullable=False, index=True
    )
    biz_type: Mapped[str] = mapped_column(
        String(30), nullable=False, default="other_in", server_default=text("'other_in'")
    )
    source_type: Mapped[Optional[str]] = mapped_column(String(30), default=None)
    source_id: Mapped[Optional[int]] = mapped_column(Integer, default=None)
    source_no: Mapped[Optional[str]] = mapped_column(String(60), default=None)
    supplier_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("suppliers.id", name="fk_wio_supplier", ondelete="SET NULL"), default=None
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="draft", server_default=text("'draft'")
    )
    total_qty: Mapped[Decimal] = mapped_column(
        NUMERIC(18, 4), nullable=False, default=Decimal("0"), server_default=text("0")
    )
    total_amount: Mapped[Decimal] = mapped_column(
        NUMERIC(18, 2), nullable=False, default=Decimal("0"), server_default=text("0")
    )
    applicant_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_wio_applicant", ondelete="SET NULL"), default=None
    )
    posted_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_wio_posted_by", ondelete="SET NULL"), default=None
    )
    posted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    voided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    void_reason: Mapped[Optional[str]] = mapped_column(Text, default=None)
    remark: Mapped[Optional[str]] = mapped_column(Text, default=None)
    created_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_wio_created_by", ondelete="SET NULL"), default=None
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=lambda: datetime.now(timezone.utc)
    )

    __table_args__ = (
        UniqueConstraint("order_no", name="uq_wio_order_no"),
        Index("ix_wio_status_created", "status", "created_at"),
        # 幂等：一张源单只能生成一张**未作废**的仓库单据。
        # ⚠️ 部分唯一索引（status <> 'void'）：普通唯一索引会让作废后的单据永久占位，
        #    用户无法重新生成。
        Index("uq_wio_source_live", "source_type", "source_id", unique=True,
              postgresql_where=text("source_id IS NOT NULL AND status <> 'void'")),
    )


class WhInboundItem(Base):
    """入库单明细（属于单头，随单头级联删除；已过账的单据不可删）。"""
    __tablename__ = "wh_inbound_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(
        ForeignKey("wh_inbound_orders.id", name="fk_wii_order", ondelete="CASCADE"), nullable=False, index=True
    )
    row_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default=text("1"))
    material_id: Mapped[int] = mapped_column(
        ForeignKey("materials.id", name="fk_wii_material", ondelete="RESTRICT"), nullable=False
    )
    location_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("warehouse_locations.id", name="fk_wii_location", ondelete="RESTRICT"), default=None
    )
    qty: Mapped[Decimal] = mapped_column(NUMERIC(18, 4), nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(
        NUMERIC(18, 6), nullable=False, default=Decimal("0"), server_default=text("0")
    )
    amount: Mapped[Decimal] = mapped_column(
        NUMERIC(18, 2), nullable=False, default=Decimal("0"), server_default=text("0")
    )
    remark: Mapped[Optional[str]] = mapped_column(Text, default=None)


class WhOutboundOrder(Base):
    """出库单（单头）。

    ``total_amount`` 是**成本金额**（过账时按移动加权平均回填），不是售价 ——
    售价属合同侧，仓库只负责数量与成本。
    ``project_node_id`` 可空：出库给某个项目/站点时可选挂项目树节点（不做节点级 ACL，
    仓库权限是全局码；挂节点只为统计口径）。
    """
    __tablename__ = "wh_outbound_orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_no: Mapped[str] = mapped_column(String(60), nullable=False)
    warehouse_id: Mapped[int] = mapped_column(
        ForeignKey("warehouses.id", name="fk_woo_warehouse", ondelete="RESTRICT"), nullable=False, index=True
    )
    biz_type: Mapped[str] = mapped_column(
        String(30), nullable=False, default="other_out", server_default=text("'other_out'")
    )
    recipient: Mapped[Optional[str]] = mapped_column(String(120), default=None)  # 领用人 / 收货方
    project_node_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("project_nodes.id", name="fk_woo_project_node", ondelete="SET NULL"), default=None
    )
    # ---- 来源单据（生成幂等 + 追溯；与入库单同口径） ----
    source_type: Mapped[Optional[str]] = mapped_column(String(30), default=None)
    source_id: Mapped[Optional[int]] = mapped_column(Integer, default=None)
    source_no: Mapped[Optional[str]] = mapped_column(String(60), default=None)
    # 收货地址快照（外部事实会变；历史送货单必须保留当时的值）
    delivery_address: Mapped[Optional[str]] = mapped_column(String(255), default=None)
    # 客户交付统计的显式依据：**客户仓出库必须留空**（客户由 warehouses.owner_customer_id 推导），
    # 自有仓卖给/送给客户时才填。报表统一读 v_outbound_customer（COALESCE），不要各自拼。
    to_customer_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("customers.id", name="fk_woo_to_customer", ondelete="SET NULL"), default=None
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="draft", server_default=text("'draft'")
    )
    total_qty: Mapped[Decimal] = mapped_column(
        NUMERIC(18, 4), nullable=False, default=Decimal("0"), server_default=text("0")
    )
    total_amount: Mapped[Decimal] = mapped_column(
        NUMERIC(18, 2), nullable=False, default=Decimal("0"), server_default=text("0")
    )
    applicant_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_woo_applicant", ondelete="SET NULL"), default=None
    )
    posted_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_woo_posted_by", ondelete="SET NULL"), default=None
    )
    posted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    voided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    void_reason: Mapped[Optional[str]] = mapped_column(Text, default=None)
    remark: Mapped[Optional[str]] = mapped_column(Text, default=None)
    created_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_woo_created_by", ondelete="SET NULL"), default=None
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=lambda: datetime.now(timezone.utc)
    )

    __table_args__ = (
        UniqueConstraint("order_no", name="uq_woo_order_no"),
        Index("ix_woo_status_created", "status", "created_at"),
        Index("uq_woo_source_live", "source_type", "source_id", unique=True,
              postgresql_where=text("source_id IS NOT NULL AND status <> 'void'")),
    )


class WhOutboundItem(Base):
    """出库单明细。``unit_cost`` / ``amount`` 在过账时由服务端回填（前端只填数量）。"""
    __tablename__ = "wh_outbound_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(
        ForeignKey("wh_outbound_orders.id", name="fk_woi_order", ondelete="CASCADE"), nullable=False, index=True
    )
    row_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default=text("1"))
    material_id: Mapped[int] = mapped_column(
        ForeignKey("materials.id", name="fk_woi_material", ondelete="RESTRICT"), nullable=False
    )
    location_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("warehouse_locations.id", name="fk_woi_location", ondelete="RESTRICT"), default=None
    )
    qty: Mapped[Decimal] = mapped_column(NUMERIC(18, 4), nullable=False)
    unit_cost: Mapped[Decimal] = mapped_column(
        NUMERIC(18, 6), nullable=False, default=Decimal("0"), server_default=text("0")
    )
    amount: Mapped[Decimal] = mapped_column(
        NUMERIC(18, 2), nullable=False, default=Decimal("0"), server_default=text("0")
    )
    remark: Mapped[Optional[str]] = mapped_column(Text, default=None)


class WhTransferOrder(Base):
    """调拨单（标准档：两步走）。

    ``draft`` →（发出）→ ``shipped``（源仓已扣、在途可见）→（接收）→ ``received``（目标仓已加）。
    在途量 = 该单 status=shipped 的明细 qty 汇总 —— **不落额外在途表**，
    避免"单据状态与在途台账"两份真源。
    """
    __tablename__ = "wh_transfer_orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_no: Mapped[str] = mapped_column(String(60), nullable=False)
    from_warehouse_id: Mapped[int] = mapped_column(
        ForeignKey("warehouses.id", name="fk_wto_from_wh", ondelete="RESTRICT"), nullable=False, index=True
    )
    to_warehouse_id: Mapped[int] = mapped_column(
        ForeignKey("warehouses.id", name="fk_wto_to_wh", ondelete="RESTRICT"), nullable=False, index=True
    )
    # v4：统一「移动单」 —— 调拨 / 采购到货 / 供货到货 / 移交都走这里。
    # transfer = 同所有者（只在仓库模块）；procurement / delivery = 跨所有者业务移动。
    movement_type: Mapped[str] = mapped_column(
        String(20), nullable=False, default="transfer", server_default=text("'transfer'")
    )
    # one_step：过账时同一事务写出+入；two_step：发出（在途）→ 接收
    mode: Mapped[str] = mapped_column(
        String(20), nullable=False, default="two_step", server_default=text("'two_step'")
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="draft", server_default=text("'draft'")
    )
    # ---- 来源单据（由移交生成的调拨单；手工建单为空） ----
    source_type: Mapped[Optional[str]] = mapped_column(String(30), default=None)
    source_id: Mapped[Optional[int]] = mapped_column(Integer, default=None)
    source_no: Mapped[Optional[str]] = mapped_column(String(60), default=None)
    total_qty: Mapped[Decimal] = mapped_column(
        NUMERIC(18, 4), nullable=False, default=Decimal("0"), server_default=text("0")
    )
    total_amount: Mapped[Decimal] = mapped_column(
        NUMERIC(18, 2), nullable=False, default=Decimal("0"), server_default=text("0")
    )
    shipped_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_wto_shipped_by", ondelete="SET NULL"), default=None
    )
    shipped_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    received_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_wto_received_by", ondelete="SET NULL"), default=None
    )
    received_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    voided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    void_reason: Mapped[Optional[str]] = mapped_column(Text, default=None)
    remark: Mapped[Optional[str]] = mapped_column(Text, default=None)
    created_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_wto_created_by", ondelete="SET NULL"), default=None
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=lambda: datetime.now(timezone.utc)
    )

    __table_args__ = (
        UniqueConstraint("order_no", name="uq_wto_order_no"),
        Index("ix_wto_status_created", "status", "created_at"),
        Index("uq_wto_source_live", "source_type", "source_id", unique=True,
              postgresql_where=text("source_id IS NOT NULL AND status <> 'void'")),
        CheckConstraint(f"movement_type IN {MOVEMENT_TYPES}", name="ck_wto_movement_type"),
        CheckConstraint(f"mode IN {MOVEMENT_MODES}", name="ck_wto_movement_mode"),
    )


class WhMovementLink(Base):
    """移动单 ↔ 业务单据（采购到货 / 供货到货 / 移交）。

    v4 §7.1：一张移动单可挂多张业务单据（采购到货 + 供货到货 = 同一笔实收），
    `(source_type, source_id)` 唯一 —— 一张业务单据只能指向一张移动单。
    业务表上的 `movement_id` 作冗余快照，权威关联在本表。
    """
    __tablename__ = "wh_movement_links"

    id: Mapped[int] = mapped_column(primary_key=True)
    movement_id: Mapped[int] = mapped_column(
        ForeignKey("wh_transfer_orders.id", name="fk_wml_movement", ondelete="CASCADE"),
        nullable=False,
    )
    source_type: Mapped[str] = mapped_column(String(30), nullable=False)
    source_id: Mapped[int] = mapped_column(Integer, nullable=False)
    source_no: Mapped[Optional[str]] = mapped_column(String(60), default=None)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("source_type", "source_id", name="uq_wml_source"),
        Index("ix_wml_movement", "movement_id"),
    )


class WhTransferItem(Base):
    """调拨明细。``unit_cost`` 在**发出时**锁定（成本随货走），接收侧按同一成本入账。"""
    __tablename__ = "wh_transfer_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(
        ForeignKey("wh_transfer_orders.id", name="fk_wti_order", ondelete="CASCADE"), nullable=False, index=True
    )
    row_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1, server_default=text("1"))
    material_id: Mapped[int] = mapped_column(
        ForeignKey("materials.id", name="fk_wti_material", ondelete="RESTRICT"), nullable=False
    )
    from_location_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("warehouse_locations.id", name="fk_wti_from_loc", ondelete="RESTRICT"), default=None
    )
    to_location_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("warehouse_locations.id", name="fk_wti_to_loc", ondelete="RESTRICT"), default=None
    )
    qty: Mapped[Decimal] = mapped_column(NUMERIC(18, 4), nullable=False)
    unit_cost: Mapped[Decimal] = mapped_column(
        NUMERIC(18, 6), nullable=False, default=Decimal("0"), server_default=text("0")
    )
    amount: Mapped[Decimal] = mapped_column(
        NUMERIC(18, 2), nullable=False, default=Decimal("0"), server_default=text("0")
    )
    remark: Mapped[Optional[str]] = mapped_column(Text, default=None)


