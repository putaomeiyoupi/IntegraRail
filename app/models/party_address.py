"""数据模型 —— 往来单位地址簿（客户 / 供应商多地址）。

⚠️ v4（2026-11-07）：地址簿已**退出采购/供货/移交业务链** —— 目的仓就是收货地，
单据上不再保存地址快照（`supply_shipments.delivery_address` /
`transfer_records.to_customer_address_id&to_display` 已于 0116 删除）。
本表暂留作主数据（联系人地址仍可在往来单位页维护），后续可整体下线。

为什么曾经需要它
----------------
供货下单的「收货地址」原先是手填自由文本，同一个客户在不同单据上写法各异，
既无法复用，也无法回答「这个客户一共有几个收货点」。地址簿把**可选地址**变成主数据，
单据上再存一份**快照**——地址会变（外部事实），历史送货单必须保留当时的值。

设计要点
--------
1. **互斥双 FK**：一行只属于一个客户或一个供应商（`ck_pa_one_party`）。
   PG 没有多态外键，所以用两列 + CHECK，而不是 `party_type + party_id` —— 后者无法建外键，
   删客户后会留下指向不存在主体的地址。
2. **默认地址唯一必须拆两条部分唯一索引**：单条 `(customer_id, supplier_id)` 在另一列为 NULL 时，
   PG 的 NULLS DISTINCT 不认为两行相等，同一客户可以并存两条默认地址（本项目踩过同类坑）。
3. `updated_at` 的 `onupdate` 必须用 **Python 端可调用值**（不是 `func.now()` 表达式）：
   asyncpg + `expire_on_commit=False` 下，服务端生成值会触发回读 → MissingGreenlet → 500
   （2026-09-10 AC4 实测，同 `SupplyShipment.updated_at` 上的长注释）。
"""
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, String, func, text
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class PartyAddress(Base):
    """客户 / 供应商的地址条目（收货地、注册地、开票地…）。"""

    __tablename__ = "party_addresses"

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("customers.id", name="fk_pa_customer", ondelete="CASCADE"), default=None
    )
    supplier_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("suppliers.id", name="fk_pa_supplier", ondelete="CASCADE"), default=None
    )
    label: Mapped[str] = mapped_column(
        String(40), nullable=False, default="收货地址", server_default=text("'收货地址'")
    )
    address: Mapped[str] = mapped_column(String(255), nullable=False)
    contact: Mapped[Optional[str]] = mapped_column(String(50), default=None)
    phone: Mapped[Optional[str]] = mapped_column(String(40), default=None)
    is_default: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    __table_args__ = (
        # 一行只能属于一个主体：既不许「两个都填」，也不许「两个都不填」
        CheckConstraint(
            "(customer_id IS NOT NULL AND supplier_id IS NULL)"
            " OR (customer_id IS NULL AND supplier_id IS NOT NULL)",
            name="ck_pa_one_party",
        ),
        # 每主体最多一个默认地址；拆两条避免另一列为 NULL 时互不判重
        Index("uq_pa_customer_default", "customer_id", unique=True,
              postgresql_where=text("is_default AND customer_id IS NOT NULL")),
        Index("uq_pa_supplier_default", "supplier_id", unique=True,
              postgresql_where=text("is_default AND supplier_id IS NOT NULL")),
        Index("ix_pa_customer", "customer_id"),
        Index("ix_pa_supplier", "supplier_id"),
    )
