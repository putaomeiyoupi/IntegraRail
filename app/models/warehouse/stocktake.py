"""数据模型 —— 仓库管理 · 盘点（R-0336 4C：从 warehouse.py 按域拆出）。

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



class WhStocktakeOrder(Base):
    """盘点单（标准档：初盘 → 复盘 → 审核调账）。

    流程与状态：
      ``draft``（建单，选范围）→(启动) ``counting``（已冻结账面快照，录初盘）
      →(提交初盘) ``recheck``（有差异则待复盘；无差异可直接审核）
      →(审核) ``posted``（按最终数量写调整流水）。
    **账面快照在启动时一次性冻结**（``book_qty`` / ``book_amount``），
    启动之后的任何出入库都不影响本单的差异口径 —— 否则盘点期间发货会让差异凭空变化。
    """
    __tablename__ = "wh_stocktake_orders"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_no: Mapped[str] = mapped_column(String(60), nullable=False)
    warehouse_id: Mapped[int] = mapped_column(
        ForeignKey("warehouses.id", name="fk_wso_warehouse", ondelete="RESTRICT"), nullable=False, index=True
    )
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="draft", server_default=text("'draft'")
    )
    scope_type: Mapped[str] = mapped_column(
        String(20), nullable=False, default="all", server_default=text("'all'")
    )  # all=全仓 / partial=按物料或库位筛选
    total_items: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    diff_items: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    counted_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_wso_counted_by", ondelete="SET NULL"), default=None
    )
    counted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    recheck_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_wso_recheck_by", ondelete="SET NULL"), default=None
    )
    recheck_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    posted_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_wso_posted_by", ondelete="SET NULL"), default=None
    )
    posted_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    voided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    void_reason: Mapped[Optional[str]] = mapped_column(Text, default=None)
    remark: Mapped[Optional[str]] = mapped_column(Text, default=None)
    created_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_wso_created_by", ondelete="SET NULL"), default=None
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=lambda: datetime.now(timezone.utc)
    )

    __table_args__ = (
        UniqueConstraint("order_no", name="uq_wso_order_no"),
        Index("ix_wso_status_created", "status", "created_at"),
    )


class WhStocktakeItem(Base):
    """盘点明细（一项 = 一个库存余额行：仓库 × 物料 × 库位）。

    ``final_qty`` 在审核时定稿：有复盘取 ``recheck_qty``，否则取 ``count_qty``。
    ``diff_amount`` 按**账面加权单价**折算（盘盈按 book 单价入账、盘亏按 book 单价冲减），
    不用"当前最新单价"——盘点是对既有账面数的修正，沿用原口径才守恒。
    """
    __tablename__ = "wh_stocktake_items"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(
        ForeignKey("wh_stocktake_orders.id", name="fk_wsi_order", ondelete="CASCADE"), nullable=False, index=True
    )
    material_id: Mapped[int] = mapped_column(
        ForeignKey("materials.id", name="fk_wsi_material", ondelete="RESTRICT"), nullable=False
    )
    location_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("warehouse_locations.id", name="fk_wsi_location", ondelete="RESTRICT"), default=None
    )
    book_qty: Mapped[Decimal] = mapped_column(NUMERIC(18, 4), nullable=False, default=Decimal("0"), server_default=text("0"))
    book_amount: Mapped[Decimal] = mapped_column(NUMERIC(18, 2), nullable=False, default=Decimal("0"), server_default=text("0"))
    book_avg_cost: Mapped[Decimal] = mapped_column(
        NUMERIC(18, 6), nullable=False, default=Decimal("0"), server_default=text("0")
    )
    count_qty: Mapped[Optional[Decimal]] = mapped_column(NUMERIC(18, 4), default=None)
    recheck_qty: Mapped[Optional[Decimal]] = mapped_column(NUMERIC(18, 4), default=None)
    final_qty: Mapped[Optional[Decimal]] = mapped_column(NUMERIC(18, 4), default=None)
    diff_qty: Mapped[Decimal] = mapped_column(NUMERIC(18, 4), nullable=False, default=Decimal("0"), server_default=text("0"))
    diff_amount: Mapped[Decimal] = mapped_column(
        NUMERIC(18, 2), nullable=False, default=Decimal("0"), server_default=text("0")
    )
    diff_reason: Mapped[Optional[str]] = mapped_column(Text, default=None)
    remark: Mapped[Optional[str]] = mapped_column(Text, default=None)

class WhStocktakeAsset(Base):
    """盘点现场记录（R-0291 P3）：扫到的码 / 人工抄到的编码。

    与 ``WhStocktakeItem`` 的分工：item 是**账面行**（物料+库位+count_qty），
    本表是**现场事实**（一件一行或一个码一行）。一物一码物料的盘点单位是「件」，
    混在数量行里无法表达「账上 3 件、现场 2 个码」。
    """

    __tablename__ = "wh_stocktake_assets"

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(
        ForeignKey("wh_stocktake_orders.id", name="fk_wsa_order", ondelete="CASCADE"),
        nullable=False,
    )
    # 系统里查得到的资产；「现场有、系统无」时为空
    asset_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("inventory_assets.id", name="fk_wsa_asset", ondelete="SET NULL"),
        default=None,
    )
    scanned_code: Mapped[str] = mapped_column(String(40), nullable=False)
    # 盘点人扫码/录入时所在的库位（判「库位不符」用；比对资产当前库位没有意义）
    scanned_location_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("warehouse_locations.id", name="fk_wsa_location", ondelete="SET NULL"),
        default=None,
    )
    scan_method: Mapped[str] = mapped_column(
        String(10), nullable=False, default="scan", server_default=text("'scan'")
    )
    scanned_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_wsa_user", ondelete="SET NULL"), default=None
    )
    scanned_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    # 该条问题的处理结果（missing / move_location / adopt / ignore …）
    resolved_action: Mapped[Optional[str]] = mapped_column(String(30), default=None)
    resolved_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    note: Mapped[Optional[str]] = mapped_column(String(200), default=None)

    __table_args__ = (
        UniqueConstraint("order_id", "scanned_code", name="uq_wsa_order_code"),
        Index("ix_wsa_order", "order_id"),
        Index("ix_wsa_asset", "asset_id"),
        # 迁移 0012 用裸 DDL 建了这个 CHECK；模型不声明 ⇒ alembic check 报 remove_constraint
        CheckConstraint("scan_method IN ('scan','manual')", name="ck_wsa_method"),
    )

