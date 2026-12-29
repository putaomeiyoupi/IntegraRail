"""数据模型 —— 仓库管理 · BOM / 组装（R-0336 4C：从 warehouse.py 按域拆出）。

设计口径与铁律见 ``app/models/warehouse/__init__.py`` 的模块 docstring。
"""
from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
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
    "transfer_out", "transfer_in", "transfer_void",
    "inbound_void", "outbound_void", "stocktake_adjust",
    # 套装（BOM）组装：移交时递归耗用组件 / 产出成品（仅出现在移交事务内）。
    # `stock_moves.biz_type` 是 String(30) 且无 CHECK，故只需登记常量。
    "out_assemble", "in_assemble",
    # 2026-12-28（走查 M-15）：数量物料「待检量」检验放行 → 可用库存（stock_moves 行）。
    "inspect_release",
)



class MaterialBom(Base):
    """套装（BOM）组成：**每 1 单位父件**需要多少子件。

    业务口径（见 `docs/system_design_kit_bom_2026-11-07.md`）：
    - 支持**任意层**树（A←B←D），递归展开时按拓扑序处理（先扣子件、最后产出父件）；
    - `is_active=False` 后不参与可配套计算，历史单据（已落 `stock_moves`）不受影响；
    - **不做 BOM 版本**：停旧建新即可；
    - 同一子件可被多个父件复用（合法结构，可配套数按产品独立计算）。

    ⚠️ 成环（A→B→A）与深度 > 10 无法用 CHECK 表达，只能由应用层（`warehouse_bom.py`）守；
       保存 / 重新启用时都要做一次 DFS。
    """
    __tablename__ = "material_boms"

    id: Mapped[int] = mapped_column(primary_key=True)
    product_material_id: Mapped[int] = mapped_column(
        ForeignKey("materials.id", name="fk_mb_product", ondelete="RESTRICT"),
        nullable=False,
    )
    component_material_id: Mapped[int] = mapped_column(
        ForeignKey("materials.id", name="fk_mb_component", ondelete="RESTRICT"),
        nullable=False,
    )
    # NUMERIC(14,4)：与物料数量口径一致（数量列全仓 4 位小数）
    qty_per: Mapped[Decimal] = mapped_column(NUMERIC(14, 4), nullable=False)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    remark: Mapped[Optional[str]] = mapped_column(String(255), default=None)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=lambda: datetime.now(timezone.utc)
    )

    __table_args__ = (
        UniqueConstraint("product_material_id", "component_material_id",
                         name="uq_mb_product_component"),
        CheckConstraint("qty_per > 0", name="ck_mb_qty_positive"),
        CheckConstraint("product_material_id <> component_material_id", name="ck_mb_not_self"),
        # 递归展开按父件查子件：只索引启用行（停用行不参与配套计算）
        Index("ix_mb_product", "product_material_id", postgresql_where=text("is_active")),
    )


class MaterialBomChange(Base):
    """套装组成（BOM）变更留痕（供需匹配 P1 / B2，2026-11-10 · 迁移 0004）。

    为什么要单独一张表：BOM 的三级锁（L0/L1/L2，方案 §1.3）允许 L1 改配比，但要求
    **强制填原因**；而 ``app/audit.py`` 的通用触发器只回答「哪一列从 A 变成 B」，
    答不了「为什么改」。这张表就是那个「为什么」，同时把停用/启用也算作 BOM 变更。

    口径：
    - 一行 = 一次成功的写操作（add / update / delete / disable / enable）；
    - ``material_id`` = **父件**（BOM 的 product_material_id），锁的判定对象就是它；
    - ``bom_row_id`` 可空且 ``ON DELETE SET NULL``：`DELETE` 行之后仍要留下这条痕迹，
      不能因为父行没了就把历史一起级联删掉；
    - ``reason`` 可空：**L0 的变更允许没有原因**（DB 不强制，L1 由应用层强制非空）。
    """

    __tablename__ = "material_bom_changes"

    id: Mapped[int] = mapped_column(primary_key=True)
    material_id: Mapped[int] = mapped_column(
        ForeignKey("materials.id", name="fk_mbc_material", ondelete="RESTRICT"), nullable=False
    )
    bom_row_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("material_boms.id", name="fk_mbc_bom_row", ondelete="SET NULL"), default=None
    )
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    # NUMERIC(14,4)：与 material_boms.qty_per 同口径
    old_qty: Mapped[Optional[Decimal]] = mapped_column(NUMERIC(14, 4), default=None)
    new_qty: Mapped[Optional[Decimal]] = mapped_column(NUMERIC(14, 4), default=None)
    reason: Mapped[Optional[str]] = mapped_column(String(200), default=None)
    actor_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_mbc_actor", ondelete="SET NULL"), default=None
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(
            "action in ('add','update','delete','disable','enable')", name="ck_mbc_action"
        ),
        Index("ix_mbc_material_id_id", "material_id", "id"),
    )


class AssemblyOrder(Base):
    """组装 / 拆解单（R-0291 P4）。

    业务原则（用户 2026-12-03）：**按什么采购就按什么入库**，出入库不组装/拆分；
    库中单独做组装/拆分，组装产出**新码**，拆解的旧码置 `disassembled` 留痕。

    拆分成本口径：组件按**各自当前均价**入账，与整机账面成本的差额记
    `cost_diff_amount`（正负皆可，零件可能比整件贵），作为损益记录，不进库存科目。
    """

    __tablename__ = "assembly_orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_no: Mapped[str] = mapped_column(String(60), nullable=False, unique=True)
    # R-0329：加工费（人工/外协）。成品成本 = Σ组件成本 + 加工费。
    #   不含在组件成本里 —— 组件成本是「买零件花的钱」，加工费是「把零件装起来花的钱」。
    labor_cost: Mapped[Decimal] = mapped_column(
        NUMERIC(14, 4), nullable=False, server_default=text("0"), default=Decimal("0")
    )
    labor_note: Mapped[Optional[str]] = mapped_column(String(200), default=None)

    # `type` 是内置名，列名保持 type、属性用 assembly_type
    assembly_type: Mapped[str] = mapped_column("type", String(16), nullable=False)
    warehouse_id: Mapped[int] = mapped_column(
        ForeignKey("warehouses.id", name="fk_ao_wh", ondelete="RESTRICT"), nullable=False
    )
    product_material_id: Mapped[int] = mapped_column(
        ForeignKey("materials.id", name="fk_ao_product", ondelete="RESTRICT"),
        nullable=False,
    )
    qty: Mapped[Decimal] = mapped_column(NUMERIC(14, 4, asdecimal=True))
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="draft", server_default=text("'draft'")
    )
    # v7 P4：同合同 SKU 转换复用组装单（AS-），打印/列表显示“转换单”
    is_conversion: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    total_cost: Mapped[Decimal] = mapped_column(
        NUMERIC(14, 4, asdecimal=True), nullable=False, default=Decimal("0"), server_default=text("0")
    )
    output_cost: Mapped[Decimal] = mapped_column(
        NUMERIC(14, 4, asdecimal=True), nullable=False, default=Decimal("0"), server_default=text("0")
    )
    cost_diff_amount: Mapped[Decimal] = mapped_column(
        NUMERIC(14, 4, asdecimal=True), nullable=False, default=Decimal("0"), server_default=text("0")
    )
    posted_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_ao_user", ondelete="SET NULL"), default=None
    )
    posted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    remark: Mapped[Optional[str]] = mapped_column(Text, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        CheckConstraint("type IN ('assemble','disassemble')", name="ck_ao_type"),
        CheckConstraint("status IN ('draft','posted','void')", name="ck_ao_status"),
        CheckConstraint("qty > 0", name="ck_ao_qty"),
        Index("ix_ao_wh", "warehouse_id"),
        Index("ix_ao_product", "product_material_id"),
    )


class AssemblyLine(Base):
    """组装/拆解明细：`direction='out'` 是被消耗的，`'in'` 是产出的。

    `asset_id` 有值 = 资产级（这台具体的设备）；为空 = 数量级（线缆按米）。
    数量级行无法挂具体码，溯源粒度到「仓库 + 时间」，不到「哪一卷」。
    """

    __tablename__ = "assembly_lines"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(
        ForeignKey("assembly_orders.id", name="fk_al_order", ondelete="CASCADE"),
        nullable=False,
    )
    direction: Mapped[str] = mapped_column(String(8), nullable=False)
    material_id: Mapped[int] = mapped_column(
        ForeignKey("materials.id", name="fk_al_material", ondelete="RESTRICT"), nullable=False
    )
    asset_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("inventory_assets.id", name="fk_al_asset", ondelete="SET NULL"), default=None
    )
    qty: Mapped[Decimal] = mapped_column(NUMERIC(14, 4, asdecimal=True))
    unit_cost: Mapped[Decimal] = mapped_column(
        NUMERIC(14, 6, asdecimal=True), nullable=False, default=Decimal("0"), server_default=text("0")
    )
    amount: Mapped[Decimal] = mapped_column(
        NUMERIC(14, 4, asdecimal=True), nullable=False, default=Decimal("0"), server_default=text("0")
    )

    __table_args__ = (
        CheckConstraint("direction IN ('in','out')", name="ck_al_dir"),
        Index("ix_al_order", "order_id"),
    )

