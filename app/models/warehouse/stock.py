"""数据模型 —— 仓库管理 · 库存余额 / 流水 / 重复核实（R-0336 4C：从 warehouse.py 按域拆出）。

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
    "transfer_out", "transfer_in", "transfer_void",
    "inbound_void", "outbound_void", "stocktake_adjust",
    # 套装（BOM）组装：移交时递归耗用组件 / 产出成品（仅出现在移交事务内）。
    # `stock_moves.biz_type` 是 String(30) 且无 CHECK，故只需登记常量。
    "out_assemble", "in_assemble",
    # 2026-12-28（走查 M-15）：数量物料「待检量」检验放行 → 可用库存（stock_moves 行）。
    "inspect_release",
)



class StockBalance(Base):
    """库存余额（当前账）。唯一性 = (仓库, 物料[, 库位])。

    ⚠️ **两条部分唯一索引**是刻意的：``location_id IS NULL`` 时 PG 不认为两行相等，
    单条三元唯一约束会允许同一 (仓库, 物料) 出现多行无库位余额。
    迁移侧必须逐字复制这两个索引的 ``postgresql_where``。
    """
    __tablename__ = "stock_balances"

    id: Mapped[int] = mapped_column(primary_key=True)
    warehouse_id: Mapped[int] = mapped_column(
        ForeignKey("warehouses.id", name="fk_sb_warehouse", ondelete="RESTRICT"),
        nullable=False,
    )
    location_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("warehouse_locations.id", name="fk_sb_location", ondelete="RESTRICT"), default=None
    )
    material_id: Mapped[int] = mapped_column(
        ForeignKey("materials.id", name="fk_sb_material", ondelete="RESTRICT"), nullable=False
    )
    qty: Mapped[Decimal] = mapped_column(
        NUMERIC(18, 4), nullable=False, default=Decimal("0"), server_default=text("0")
    )
    amount: Mapped[Decimal] = mapped_column(
        NUMERIC(18, 2), nullable=False, default=Decimal("0"), server_default=text("0")
    )
    # ⚠️ **没有 avg_cost 列**：均价 = amount / qty，纯派生（§3.8 B1）。
    #    存一份就得在 8 处赋值点同步，任何一处漏写就会出现「均价与金额不符」；
    #    而且「先 round(…, 6) 再乘数量」本身就是尾差来源。读取一律走 router 的 `_avg_cost()`。
    # 2026-12-28（走查 M-15）：数量物料「待检量」两栏（与可用 qty/amount 分开记账）。
    #   qty/amount = **可用量**（可出库/调拨/组装/预留）；pending_* = 客户退回选「待检」的
    #   实物（已在我方仓、但未检验放行，不能被消耗）。检验放行时 pending → qty。
    #   ⚠️ 这两个字段只允许在 `app/inventory_actions.py` 的 pending_in / pending_release 写。
    pending_qty: Mapped[Decimal] = mapped_column(
        NUMERIC(18, 4), nullable=False, default=Decimal("0"), server_default=text("0")
    )
    pending_amount: Mapped[Decimal] = mapped_column(
        NUMERIC(18, 2), nullable=False, default=Decimal("0"), server_default=text("0")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=lambda: datetime.now(timezone.utc)
    )

    __table_args__ = (
        Index(
            "uq_sb_wh_mat_loc", "warehouse_id", "material_id", "location_id",
            unique=True, postgresql_where=text("location_id IS NOT NULL"),
        ),
        Index(
            "uq_sb_wh_mat_noloc", "warehouse_id", "material_id",
            unique=True, postgresql_where=text("location_id IS NULL"),
        ),
        Index("ix_sb_warehouse_material", "warehouse_id", "material_id"),
    )


class StockMove(Base):
    """库存流水（append-only；**不删不改**）。

    任何库存变动（入库/出库/调拨进/调拨出/盘点调整）都写一行，``qty_delta`` / ``amount_delta``
    带符号；``balance_qty`` / ``balance_amount`` 是**该次变动后**的余额快照，
    供追溯与对账（即使余额表被并发更新也能还原历史时点）。
    ``doc_*`` 指向来源单据；``source_*`` 记录上游业务单（如采购到货单 AR-001）。
    """
    __tablename__ = "stock_moves"

    id: Mapped[int] = mapped_column(primary_key=True)
    warehouse_id: Mapped[int] = mapped_column(
        ForeignKey("warehouses.id", name="fk_sm_warehouse", ondelete="RESTRICT"), nullable=False
    )
    location_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("warehouse_locations.id", name="fk_sm_location", ondelete="RESTRICT"), default=None
    )
    material_id: Mapped[int] = mapped_column(
        ForeignKey("materials.id", name="fk_sm_material", ondelete="RESTRICT"), nullable=False
    )
    biz_type: Mapped[str] = mapped_column(String(30), nullable=False)
    qty_delta: Mapped[Decimal] = mapped_column(NUMERIC(18, 4), nullable=False)
    amount_delta: Mapped[Decimal] = mapped_column(NUMERIC(18, 2), nullable=False)
    unit_cost: Mapped[Decimal] = mapped_column(
        NUMERIC(18, 6), nullable=False, default=Decimal("0"), server_default=text("0")
    )
    balance_qty: Mapped[Decimal] = mapped_column(NUMERIC(18, 4), nullable=False)
    balance_amount: Mapped[Decimal] = mapped_column(NUMERIC(18, 2), nullable=False)
    doc_type: Mapped[Optional[str]] = mapped_column(String(20), default=None)
    doc_id: Mapped[Optional[int]] = mapped_column(Integer, default=None)
    doc_no: Mapped[Optional[str]] = mapped_column(String(60), default=None)
    doc_item_id: Mapped[Optional[int]] = mapped_column(Integer, default=None)
    source_type: Mapped[Optional[str]] = mapped_column(String(30), default=None)
    source_id: Mapped[Optional[int]] = mapped_column(Integer, default=None)
    source_no: Mapped[Optional[str]] = mapped_column(String(60), default=None)
    operator_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_sm_operator", ondelete="SET NULL"), default=None
    )
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    remark: Mapped[Optional[str]] = mapped_column(Text, default=None)
    # R-0291 P2：来源标识 —— auto（业务单据驱动）/ manual（人工建单）/ system（期初、盘点）。
    #   ⚠️ server_default 只用于**回填历史行**；新代码路径必须显式传（否则漏写会被伪装成人工）。
    entry_origin: Mapped[str] = mapped_column(
        String(16), nullable=False, default="manual", server_default=text("'manual'")
    )
    # R-0291 P2：合同维度（L1 来源追溯）。自动流水由调用方传入，人工单据为空。
    purchase_contract_id: Mapped[Optional[int]] = mapped_column(Integer, default=None)
    supply_contract_id: Mapped[Optional[int]] = mapped_column(Integer, default=None)

    __table_args__ = (
        Index("ix_sm_wh_mat_time", "warehouse_id", "material_id", "occurred_at"),
        Index("ix_sm_doc", "doc_type", "doc_id"),
        Index("ix_sm_source", "source_type", "source_id"),
        Index("ix_sm_purchase_contract", "purchase_contract_id"),
        Index("ix_sm_supply_contract", "supply_contract_id"),
        # 迁移用裸 DDL 建；模型补声明，否则 alembic check 报 remove_constraint
        CheckConstraint(
            "entry_origin IN ('auto','manual','system')",
            name="ck_sm_entry_origin",
        ),
    )


class StockPendingLog(Base):
    """数量物料「待检量」台账流水（append-only；2026-12-28 走查 M-15）。

    待检货 = 客户退回处置选「待检」的数量记账物料：已回到我方仓、但未检验放行，
    不能出库/调拨/组装/预留（不计入 `stock_balances.qty` 可用量，另记 `pending_qty`）。
    每次待检量增减写一行：
      - `in_return_pending`：客户退回待检（待检量 +）；
      - `inspect_release`：检验放行（待检量 −，同时 `stock_in` 增加可用量并写 stock_moves）。
    与 `stock_moves` 同为本项目「台账流水」风格：只增不改；`balance_*` 是变动后的待检结存。
    """
    __tablename__ = "stock_pending_logs"

    id: Mapped[int] = mapped_column(primary_key=True)
    warehouse_id: Mapped[int] = mapped_column(
        ForeignKey("warehouses.id", name="fk_spl_warehouse", ondelete="RESTRICT"), nullable=False
    )
    material_id: Mapped[int] = mapped_column(
        ForeignKey("materials.id", name="fk_spl_material", ondelete="RESTRICT"), nullable=False
    )
    biz_type: Mapped[str] = mapped_column(String(30), nullable=False)
    qty_delta: Mapped[Decimal] = mapped_column(NUMERIC(18, 4), nullable=False)
    amount_delta: Mapped[Decimal] = mapped_column(NUMERIC(18, 2), nullable=False)
    unit_cost: Mapped[Decimal] = mapped_column(
        NUMERIC(18, 6), nullable=False, default=Decimal("0"), server_default=text("0")
    )
    balance_qty: Mapped[Decimal] = mapped_column(NUMERIC(18, 4), nullable=False)
    balance_amount: Mapped[Decimal] = mapped_column(NUMERIC(18, 2), nullable=False)
    doc_type: Mapped[Optional[str]] = mapped_column(String(20), default=None)
    doc_id: Mapped[Optional[int]] = mapped_column(Integer, default=None)
    doc_no: Mapped[Optional[str]] = mapped_column(String(60), default=None)
    doc_item_id: Mapped[Optional[int]] = mapped_column(Integer, default=None)
    operator_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_spl_operator", ondelete="SET NULL"), default=None
    )
    occurred_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    remark: Mapped[Optional[str]] = mapped_column(Text, default=None)

    __table_args__ = (
        Index("ix_spl_wh_mat_time", "warehouse_id", "material_id", "occurred_at"),
        Index("ix_spl_doc", "doc_type", "doc_id"),
    )


class StockOverlapReview(Base):
    """疑似重复核实记录（R-0328 / 方案 v2.1 §7.4）。

    quantity 物料的 D2（到货 vs 手工入库各记一次）**不设入口拦截** —— 拦截会逼现场造假绕开，
    而且「真有两批货」是常见情况。改为事后把候选摆出来，人工给结论。

    status：
      - `pending`   已登记未核实（暂不处理的也留在这里，下次复查仍出现）
      - `duplicate` 确认重复（应开反向单冲减）
      - `both_ok`   确认是两批货（不是重复）
    """
    __tablename__ = "stock_overlap_reviews"

    id: Mapped[int] = mapped_column(primary_key=True)
    move_id_auto: Mapped[int] = mapped_column(
        ForeignKey("stock_moves.id", name="fk_sor_auto", ondelete="CASCADE"), nullable=False)
    move_id_manual: Mapped[int] = mapped_column(
        ForeignKey("stock_moves.id", name="fk_sor_manual", ondelete="CASCADE"), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="pending",
                                        default="pending")
    note: Mapped[Optional[str]] = mapped_column(String(300), default=None)
    reviewed_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_sor_user", ondelete="SET NULL"), default=None)
    reviewed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("move_id_auto", "move_id_manual", name="uq_sor_pair"),
        CheckConstraint("status IN ('pending', 'duplicate', 'both_ok')", name="ck_sor_status"),
        Index("ix_sor_status", "status"),
    )

class StockReservation(Base):
    """供货库存预留（v7 P3）：数量记账物料被供货承诺占用的数量。

    一物一码不建行（码绑定即预留）；数量物料 `available = balance.qty − Σ active`。
    """
    __tablename__ = "stock_reservations"

    id: Mapped[int] = mapped_column(primary_key=True)
    material_id: Mapped[int] = mapped_column(
        ForeignKey("materials.id", name="fk_sr_material", ondelete="RESTRICT"))
    warehouse_id: Mapped[int] = mapped_column(
        ForeignKey("warehouses.id", name="fk_sr_warehouse", ondelete="RESTRICT"))
    supply_item_id: Mapped[int] = mapped_column(
        ForeignKey("supply_items.id", name="fk_sr_item", ondelete="CASCADE"))
    supply_shipment_id: Mapped[int] = mapped_column(
        ForeignKey("supply_shipments.id", name="fk_sr_shipment", ondelete="CASCADE"))
    qty: Mapped[Decimal] = mapped_column(NUMERIC(18, 4), nullable=False)
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="active", server_default=text("'active'"))
    consumed_transfer_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("transfer_records.id", name="fk_sr_transfer", ondelete="SET NULL"), default=None)
    created_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_sr_created_by", ondelete="SET NULL"), default=None)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(),
        onupdate=lambda: datetime.now(timezone.utc))

    __table_args__ = (
        Index("ix_sr_material_wh_status", "material_id", "warehouse_id", "status"),
        Index("ix_sr_shipment", "supply_shipment_id"),
    )
