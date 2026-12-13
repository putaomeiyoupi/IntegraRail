"""数据模型（SQLAlchemy 2.0 声明式）—— 包形态。

域：finance

⚠️ 本文件由审计批次 C 从 `app/models.py` 机械拆出，**内容逐字未改**；
新增/修改模型请改本文件，不要再去找 `app/models.py`（已不存在）。
"""
from .base import Base
from datetime import date, datetime, timezone
from decimal import Decimal
from sqlalchemy import BigInteger, Date, DateTime, ForeignKey, Index, Integer, NUMERIC, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column
from typing import Optional

# ------------------------- 收付款 -------------------------
class SupplyCollection(Base):  # 甲方收款
    __tablename__ = "supply_collections"
    id: Mapped[int] = mapped_column(primary_key=True)
    contract_id: Mapped[int] = mapped_column(ForeignKey("supply_contracts.id", ondelete="CASCADE"), index=True)
    collection_no: Mapped[str] = mapped_column(String(60), unique=True, index=True)
    pricing_apply_id: Mapped[Optional[int]] = mapped_column(ForeignKey("pricing_applies.id", name="fk_supply_collections_pricing_apply_id", ondelete="SET NULL"), index=True)
    supply_item_id: Mapped[Optional[int]] = mapped_column(ForeignKey("supply_items.id", name="fk_supply_collections_supply_item_id", ondelete="CASCADE"), default=None, index=True)
    amount: Mapped[Decimal] = mapped_column(NUMERIC(14, 2, asdecimal=True))
    collect_date: Mapped[date] = mapped_column(Date)
    payer: Mapped[Optional[str]] = mapped_column(String(150), default=None)
    method: Mapped[Optional[str]] = mapped_column(String(40), default=None)
    remark: Mapped[Optional[str]] = mapped_column(Text, default=None)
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
        Index("ix_supply_collections_contract_id_id", "contract_id", "id"),
    )


class PurchasePayment(Base):  # 供应商付款
    __tablename__ = "purchase_payments"
    id: Mapped[int] = mapped_column(primary_key=True)
    created_by: Mapped[Optional[int]] = mapped_column(Integer, default=None, index=True)  # 操作人（用户 id）
    contract_id: Mapped[int] = mapped_column(ForeignKey("purchase_contracts.id", ondelete="CASCADE"), index=True)
    purchase_item_id: Mapped[Optional[int]] = mapped_column(ForeignKey("purchase_items.id", ondelete="CASCADE"), default=None, index=True)
    # 对应请款（计价申请记录）：必选。付款按所选期数对应设备的「本期请款金额」占比分摊；
    # 无具体项目请款（整笔请款）强制全合同按各设备金额占比分摊，不绑定单条明细。
    pricing_apply_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("purchase_pricing_applies.id", name="fk_purchase_payments_pricing_apply_id", ondelete="SET NULL"),
        default=None, index=True)
    payment_no: Mapped[str] = mapped_column(String(60), unique=True, index=True)
    amount: Mapped[Decimal] = mapped_column(NUMERIC(14, 2, asdecimal=True))
    # 作废标记（0097 / R-0232 P2-2）：单向 NULL→非空（B3 作废不复活）；预留，无端点。
    voided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    # 作废原因 / 操作人（0104 / R-0247）：作废簿要能回答「谁、为什么」（P2-6 四项里的后两项）。
    # 幂等不覆盖 —— 重复作废不得刷新这两个值（作废是终态，B3）。
    void_reason: Mapped[Optional[str]] = mapped_column(String(200), default=None)
    voided_by: Mapped[Optional[int]] = mapped_column(Integer, default=None)
    pay_date: Mapped[date] = mapped_column(Date)
    payee: Mapped[Optional[str]] = mapped_column(String(150), default=None)
    method: Mapped[Optional[str]] = mapped_column(String(40), default=None)
    remark: Mapped[Optional[str]] = mapped_column(Text, default=None)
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
        Index("ix_purchase_payments_contract_id_id", "contract_id", "id"),
    )


class SupplyCollectionShare(Base):  # 收款分摊明细（2026-10-18 落库）
    """一笔收款给每台供货设备分了多少——与 received_amount 回写**同事务**写入。

    只增不改（收付款无编辑/删除端点）⇒ 无需回滚路径。
    落库前的历史收款没有份额行，前端据此显示「未记录分摊明细」，不反推。
    """
    __tablename__ = "supply_collection_shares"
    id: Mapped[int] = mapped_column(primary_key=True)
    collection_id: Mapped[int] = mapped_column(
        ForeignKey("supply_collections.id", name="fk_supply_collection_shares_collection_id", ondelete="CASCADE"), index=True)
    supply_item_id: Mapped[int] = mapped_column(
        ForeignKey("supply_items.id", name="fk_supply_collection_shares_supply_item_id", ondelete="CASCADE"), index=True)
    # 本笔分给该设备的金额（apportion_with_cap 整数分结果，Σ == 收款金额）
    share_amount: Mapped[Decimal] = mapped_column(NUMERIC(14, 2, asdecimal=True))
    # 分摊权重快照：整笔请款=该行 line_amount；普通请款=本期请款明细 amount 快照。
    # 指定归属明细的收款此列为 NULL（全额进一行，无比例含义）。
    weight: Mapped[Optional[Decimal]] = mapped_column(NUMERIC(14, 2, asdecimal=True), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # updated_at 同 SupplyCollection：Python 端可调用（asyncpg + expire_on_commit=False 下
    # SQL 表达式会触发隐式回读抛 MissingGreenlet，见 SupplyCollection 注释）。本表只插不改，
    # 触发器按房规统一建（对象差分测试比对）。
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    __table_args__ = (
        # 分摊明细弹窗 / list 响应回填：WHERE collection_id IN (...) ORDER BY id
        Index("ix_supply_collection_shares_collection_id_id", "collection_id", "id"),
    )


class PurchasePaymentShare(Base):  # 付款分摊明细（2026-10-18 落库）
    """一笔付款给每台采购设备分了多少——与 paid_amount 回写**同事务**写入。

    供货侧 SupplyCollectionShare 的对称结构。
    """
    __tablename__ = "purchase_payment_shares"
    id: Mapped[int] = mapped_column(primary_key=True)
    payment_id: Mapped[int] = mapped_column(
        ForeignKey("purchase_payments.id", name="fk_purchase_payment_shares_payment_id", ondelete="CASCADE"), index=True)
    purchase_item_id: Mapped[int] = mapped_column(
        ForeignKey("purchase_items.id", name="fk_purchase_payment_shares_purchase_item_id", ondelete="CASCADE"), index=True)
    share_amount: Mapped[Decimal] = mapped_column(NUMERIC(14, 2, asdecimal=True))
    weight: Mapped[Optional[Decimal]] = mapped_column(NUMERIC(14, 2, asdecimal=True), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    __table_args__ = (
        Index("ix_purchase_payment_shares_payment_id_id", "payment_id", "id"),
    )


class AmountEvent(Base):
    """金额变动事件账（0098 / R-0235 P4′，DEC-1=D 的金额侧）。append-only。

    `supply_items.received_amount` / `purchase_items.paid_amount` 没有独立事实源
    （分摊行是 2026-10-18 才落库的，历史列值无法复现）⇒ 金额侧的唯一可验证性来自
    「列每次被改都留一条 NEW−OLD 差分」。写入方只有 DB 触发器
    `ssr_amount_event_log`（SQL 真源 = `app/amount_events.py`，盖住 4 处裸 SQL 回写），
    应用层**禁止**直接 INSERT/UPDATE/DELETE 本表。

    🔴 telescoping 恒等式（backfill 期初行 + ΣΔ == 列）只能证明「**不漏记**」，
    不能证明「**列对**」——错误的写路径会被如实记账。**禁止**当金额正确性校验用。

    `item_id` 多态指向 supply_items / purchase_items（按 side 区分），刻意**无 FK**
    （两表二选一建不了单 FK；测试还原器按水位线清行也无 FK 依赖）。
    `txid` = txid_current()（同事务多条变动可归组）；期初 backfill 行该列为 NULL。
    """
    __tablename__ = "amount_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    side: Mapped[str] = mapped_column(String(10))              # 'supply' | 'purchase'
    item_id: Mapped[int] = mapped_column(Integer)              # 明细 id（多态，无 FK）
    delta: Mapped[Decimal] = mapped_column(NUMERIC(14, 4, asdecimal=True))  # NEW−OLD
    txid: Mapped[Optional[int]] = mapped_column(BigInteger, default=None)   # 事务 id；backfill 行 NULL
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    op: Mapped[str] = mapped_column(String(40))                # '<表名>.<列名>' | 'backfill'

    __table_args__ = (
        # 事件账主读法：按明细拉全事件序列（恒等式对账 / 追溯变动史）
        Index("ix_amount_events_side_item_id", "side", "item_id"),
    )
