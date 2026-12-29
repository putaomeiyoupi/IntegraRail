"""数据模型 —— 仓库管理 · 仓库 / 库位（R-0336 4C：从 warehouse.py 按域拆出）。

设计口径与铁律见 ``app/models/warehouse/__init__.py`` 的模块 docstring。
"""
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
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



class Warehouse(Base):
    """仓库档案。

    删除语义 = **停用**（``is_active``）：已有库存或历史单据的仓库不物理删
    （业务层 400 拦截），编码永不回收（对齐 DEC-3）。
    ``location_enabled`` 是**一次性开关**：一旦该仓产生过带库位的库存/流水，不允许再关闭
    （否则既有库位账会变成"看不见的孤儿"，见 routers 侧的 `_assert_location_toggle`）。
    """
    __tablename__ = "warehouses"

    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(40), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False, index=True)
    warehouse_type: Mapped[str] = mapped_column(
        String(30), nullable=False, default="main", server_default=text("'main'")
    )
    address: Mapped[Optional[str]] = mapped_column(String(255), default=None)
    manager_user_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_wh_manager", ondelete="SET NULL"), default=None
    )
    location_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    # ---- 所有者：self = 自己的仓（进=得到所有权，出=失去）；其余 = 非自有（只记录货在哪）----
    # ⚠️ 一个事实只存一处：**没有 is_owned 布尔列**，`owner_type='self'` 本身就是「自己的」。
    owner_type: Mapped[str] = mapped_column(
        String(20), nullable=False, default=OWNER_SELF, server_default=text("'self'")
    )
    owner_customer_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("customers.id", name="fk_wh_owner_customer", ondelete="RESTRICT"), default=None
    )
    owner_supplier_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("suppliers.id", name="fk_wh_owner_supplier", ondelete="RESTRICT"), default=None
    )
    owner_name: Mapped[Optional[str]] = mapped_column(String(150), default=None)
    # v4：客户/供应商没有实体仓时，建一个**虚拟仓**用于统计（同样是仓，参与入/出）
    is_virtual: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    is_default: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    remark: Mapped[Optional[str]] = mapped_column(Text, default=None)
    created_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_wh_created_by", ondelete="SET NULL"), default=None
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=lambda: datetime.now(timezone.utc)
    )

    __table_args__ = (
        UniqueConstraint("code", name="uq_wh_code"),
        # 一个 CHECK 同时保证「类型合法」与「标识列一一对应」：
        # self 三列必须全空；customer/supplier/other 各填其一、其余为空。
        # ⚠️ 不要拆成多条小 CHECK —— 拆开会出现「self 却挂着 owner_customer_id」这类漏网组合。
        CheckConstraint(
            "(owner_type = 'self'     AND owner_customer_id IS NULL     AND owner_supplier_id IS NULL     AND owner_name IS NULL)"
            " OR (owner_type = 'customer' AND owner_customer_id IS NOT NULL AND owner_supplier_id IS NULL     AND owner_name IS NULL)"
            " OR (owner_type = 'supplier' AND owner_customer_id IS NULL     AND owner_supplier_id IS NOT NULL AND owner_name IS NULL)"
            " OR (owner_type = 'other'    AND owner_customer_id IS NULL     AND owner_supplier_id IS NULL     AND owner_name IS NOT NULL)",
            name="ck_warehouses_owner",
        ),
        # 默认仓**每所有者最多一个**（只作下拉预选，绝不限制仓数量）；
        # supplier/other 无 id 可索引时由应用层保证，其余拆开避免 NULL 互相干扰
        Index("uq_warehouses_default_owned", "is_default", unique=True,
              postgresql_where=text("is_default AND owner_type = 'self'")),
        Index("uq_warehouses_default_customer", "owner_customer_id", unique=True,
              postgresql_where=text("is_default AND owner_customer_id IS NOT NULL")),
        Index("uq_warehouses_default_supplier", "owner_supplier_id", unique=True,
              postgresql_where=text("is_default AND owner_supplier_id IS NOT NULL")),
    )


class WarehouseLocation(Base):
    """库位（仓库启用 ``location_enabled`` 后才可维护与使用）。

    删除语义 = 停用；有库存（qty != 0）或历史流水的库位不可删（业务层 400）。
    """
    __tablename__ = "warehouse_locations"

    id: Mapped[int] = mapped_column(primary_key=True)
    warehouse_id: Mapped[int] = mapped_column(
        ForeignKey("warehouses.id", name="fk_whl_warehouse", ondelete="RESTRICT"),
        nullable=False, index=True,
    )
    code: Mapped[str] = mapped_column(String(40), nullable=False)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    zone: Mapped[Optional[str]] = mapped_column(String(60), default=None)  # 库区（自由文本）
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default=text("0"))
    remark: Mapped[Optional[str]] = mapped_column(Text, default=None)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=lambda: datetime.now(timezone.utc)
    )

    __table_args__ = (
        UniqueConstraint("warehouse_id", "code", name="uq_whl_wh_code"),
    )


