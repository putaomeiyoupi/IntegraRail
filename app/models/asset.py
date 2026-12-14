# -*- coding: utf-8 -*-
"""一物一码资产台账（R-0291 P2）。

四张表
------
- `AssetCodeSeq`      件号全局序列（单行，只增不回收）
- `InventoryAsset`    个体台账（serial 物料每件一行）
- `WhDocAsset`        单据 ↔ 资产（单据仍是数量行，一件挂一条）
- `AssetLabelReprint` 标签补打记录

⚠️ 表结构真源是迁移 `0006_inventory_assets`（手写 DDL）。本文件的列名、类型、FK 名、
   索引名必须与它**逐字一致**，否则 `alembic check` 的对象差分守卫会报 drift。
"""
from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Optional

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base

# 状态/角色/来源常量真源 = app/constants.py（R-0333）；此处 re-export。
from ..constants import (  # noqa: F401
    ASSET_STATUSES, DOC_ASSET_ROLES, ENTRY_ORIGINS, LABEL_STATUSES,
)

# ASSET_STATUSES / LABEL_STATUSES / DOC_ASSET_ROLES / ENTRY_ORIGINS
# 的真源 = app/constants.py（R-0333）；本文件仅 re-export（见顶部 import）。


class AssetCodeSeq(Base):
    """件号全局序列 —— **单行**（id=1），`SELECT ... FOR UPDATE` 后递增。

    为什么不复用 `allocate_no`：那套允许「未打印可回收」，对单据号合理，
    对**贴在设备上的实物码**是灾难（回收后新实物占用旧号，历史追溯直接错乱）。
    """

    __tablename__ = "asset_code_seq"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    next_seq: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=1, server_default=text("1")
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        # 单行表：id 恒为 1；序号恒为正（迁移 0005 裸 DDL 建的，模型补声明）
        CheckConstraint("id = 1", name="ck_asset_code_seq_single"),
        CheckConstraint("next_seq >= 1", name="ck_asset_code_seq_positive"),
    )


class InventoryAsset(Base):
    """个体台账：一件一行，`asset_code` 终身不变。"""

    __tablename__ = "inventory_assets"

    id: Mapped[int] = mapped_column(primary_key=True)
    asset_code: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    material_id: Mapped[int] = mapped_column(
        ForeignKey("materials.id", name="fk_ia_material", ondelete="RESTRICT"), nullable=False
    )
    # 入库时的物料编码快照：物料停用/改名后，历史码仍能自解释（护栏 G2）
    material_code_snapshot: Mapped[str] = mapped_column(String(40), nullable=False)

    warehouse_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("warehouses.id", name="fk_ia_warehouse", ondelete="RESTRICT"), default=None
    )
    location_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("warehouse_locations.id", name="fk_ia_location", ondelete="SET NULL"), default=None
    )
    # ⚠️ 长度 24 不是 16：`pending_inspection` 有 18 字符（0011 修正过列宽）
    status: Mapped[str] = mapped_column(
        String(24), nullable=False, default="in_stock", server_default=text("'in_stock'")
    )

    unit_cost: Mapped[Decimal] = mapped_column(
        Numeric(18, 4), nullable=False, default=Decimal("0"), server_default=text("0")
    )
    vendor_serial: Mapped[Optional[str]] = mapped_column(String(120), default=None)
    label_status: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default=text("'pending'")
    )
    confirmed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)

    inbound_doc_type: Mapped[Optional[str]] = mapped_column(String(20), default=None)
    inbound_doc_id: Mapped[Optional[int]] = mapped_column(Integer, default=None)
    inbound_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    outbound_doc_type: Mapped[Optional[str]] = mapped_column(String(20), default=None)
    outbound_doc_id: Mapped[Optional[int]] = mapped_column(Integer, default=None)
    outbound_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)

    customer_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("customers.id", name="fk_ia_customer", ondelete="SET NULL"), default=None
    )
    # **当前归属**的供货合同：合同货建码即写；移交时写成交付的那份（2026-12-13）。
    contract_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("supply_contracts.id", name="fk_ia_contract", ondelete="SET NULL"), default=None
    )
    inbound_purchase_contract_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("purchase_contracts.id", name="fk_ia_in_purchase", ondelete="SET NULL"), default=None
    )
    # **入库绑定快照**（只读）：建码时若是合同货就写供货合同，备库存货为 NULL。
    # 移交会改 `contract_id`（当前归属），作废冲销时按本列还原 —— 否则备库存货会被永久绑死。
    # ⚠️ 2026-12-13 前本列无任何写入方（死字段），现由 `allocate_assets_for_inbound` 写入。
    allocated_supply_contract_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("supply_contracts.id", name="fk_ia_alloc_supply", ondelete="SET NULL"), default=None
    )
    parent_asset_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("inventory_assets.id", name="fk_ia_parent", ondelete="SET NULL"), default=None
    )
    # 项目去向（P3-B）：`delivered` 时与 warehouse_id 二选一 —— 进了客户仓 or 装在项目现场
    project_node_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("project_nodes.id", name="fk_ia_project_node", ondelete="SET NULL"), default=None
    )
    # 现场装机 → 客户仓 的手工确认（附件挂在 owner_type='asset' 上作佐证）
    delivery_confirmed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    delivery_confirmed_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_ia_confirmed_by", ondelete="SET NULL"), default=None
    )
    delivery_note: Mapped[Optional[str]] = mapped_column(String(500), default=None)
    remark: Mapped[Optional[str]] = mapped_column(Text, default=None)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(),
        onupdate=lambda: datetime.now().astimezone(),
    )

    __table_args__ = (
        Index("ix_ia_material", "material_id"),
        Index("ix_ia_wh_status", "warehouse_id", "status"),
        Index("ix_ia_parent", "parent_asset_id"),
        Index("ix_ia_project_node", "project_node_id"),
        Index(
            "uq_ia_vendor_serial", "material_id", "vendor_serial", unique=True,
            postgresql_where=text("vendor_serial IS NOT NULL AND vendor_serial <> ''"),
        ),
        # 下面两个 CHECK 是迁移用裸 DDL 建的；模型不声明 ⇒ alembic check 一直报 remove_constraint
        CheckConstraint(
            "status IN (" + ", ".join("'" + x + "'" for x in ASSET_STATUSES) + ")",
            name="ck_ia_status",
        ),
        CheckConstraint(
            "label_status IN ('pending','printed','confirmed')", name="ck_ia_label",
        ),
    )


class WhDocAsset(Base):
    """单据 ↔ 资产关联。单据**不展开成 N 行**，用本表挂 N 个资产。"""

    __tablename__ = "wh_doc_assets"

    id: Mapped[int] = mapped_column(primary_key=True)
    doc_type: Mapped[str] = mapped_column(String(20), nullable=False)
    doc_id: Mapped[int] = mapped_column(Integer, nullable=False)
    doc_item_id: Mapped[Optional[int]] = mapped_column(Integer, default=None)
    asset_id: Mapped[int] = mapped_column(
        ForeignKey("inventory_assets.id", name="fk_wda_asset", ondelete="RESTRICT"), nullable=False
    )
    role: Mapped[str] = mapped_column(
        String(16), nullable=False, default="deliver", server_default=text("'deliver'")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    __table_args__ = (
        Index("ix_wda_doc", "doc_type", "doc_id"),
        Index("ix_wda_asset", "asset_id"),
        CheckConstraint(
            "role IN (" + ", ".join("'" + x + "'" for x in DOC_ASSET_ROLES) + ")",
            name="ck_wda_role",
        ),
    )


class AssetLabelReprint(Base):
    """标签补打记录：补打**同一个码**，不生成新码；次数异常可作审计线索。"""

    __tablename__ = "asset_label_reprints"

    id: Mapped[int] = mapped_column(primary_key=True)
    asset_id: Mapped[int] = mapped_column(
        ForeignKey("inventory_assets.id", name="fk_alr_asset", ondelete="CASCADE"), nullable=False
    )
    reprinted_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_alr_user", ondelete="SET NULL"), default=None
    )
    reprinted_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    note: Mapped[Optional[str]] = mapped_column(String(200), default=None)

    __table_args__ = (Index("ix_alr_asset", "asset_id"),)


__all__ = [
    "ASSET_STATUSES", "LABEL_STATUSES", "DOC_ASSET_ROLES", "ENTRY_ORIGINS",
    "AssetCodeSeq", "InventoryAsset", "WhDocAsset", "AssetLabelReprint", "AssetCostChange",
]

class AssetCostChange(Base):
    """资产成本变更历史（R-0291 P4）。

    为什么独立成表而不是在资产上留个 `last_revalue`：成本会变多次
    （拆解重估、将来的盘点调整/成本重算），只留最后一次就查不出轨迹。
    """

    __tablename__ = "asset_cost_changes"

    id: Mapped[int] = mapped_column(primary_key=True)
    asset_id: Mapped[int] = mapped_column(
        ForeignKey("inventory_assets.id", name="fk_acc_asset", ondelete="CASCADE"),
        nullable=False,
    )
    # 精度与迁移 0015 一致（14,6）；写成 18,6 会让 alembic check 报 modify_type
    old_cost: Mapped[Decimal] = mapped_column(Numeric(14, 6), nullable=False)
    new_cost: Mapped[Decimal] = mapped_column(Numeric(14, 6), nullable=False)
    diff: Mapped[Decimal] = mapped_column(Numeric(14, 6), nullable=False)
    # 依据哪张单：disassembly / assembly / stocktake / manual …
    source_type: Mapped[str] = mapped_column(String(30), nullable=False)
    source_id: Mapped[Optional[int]] = mapped_column(Integer, default=None)
    source_no: Mapped[Optional[str]] = mapped_column(String(60), default=None)
    changed_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_acc_user", ondelete="SET NULL"), default=None
    )
    changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    note: Mapped[Optional[str]] = mapped_column(String(200), default=None)

    __table_args__ = (
        # 迁移 0015 建的是 (asset_id, changed_at DESC)；这里按普通升序声明，
        # 由迁移 0016 把库里的索引重建为一致形态（desc 无法在模型里表达为普通 Index）。
        Index("ix_acc_asset", "asset_id", "changed_at"),
    )
