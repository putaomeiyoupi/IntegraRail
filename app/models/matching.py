"""数据模型（SQLAlchemy 2.0 声明式）—— 包形态。

域：matching

⚠️ 本文件由审计批次 C 从 `app/models.py` 机械拆出，**内容逐字未改**；
新增/修改模型请改本文件，不要再去找 `app/models.py`（已不存在）。
"""
from .base import Base
from datetime import datetime, timezone
from decimal import Decimal
from sqlalchemy import DateTime, ForeignKey, NUMERIC, Text, func
from sqlalchemy.orm import Mapped, mapped_column
from typing import Optional

# ------------------------- 支付匹配（资金流向） -------------------------
# P2d-2：供需匹配表 `supply_demand_matches` 已删除（迁移 0007）；此处只保留资金匹配。
class PaymentMatch(Base):  # 资金流向匹配
    __tablename__ = "payment_matches"
    id: Mapped[int] = mapped_column(primary_key=True)
    collection_id: Mapped[int] = mapped_column(ForeignKey("supply_collections.id", ondelete="CASCADE"), index=True)
    payment_id: Mapped[int] = mapped_column(ForeignKey("purchase_payments.id", ondelete="CASCADE"), index=True)
    matched_amount: Mapped[Decimal] = mapped_column(NUMERIC(14, 2, asdecimal=True))
    note: Mapped[Optional[str]] = mapped_column(Text, default=None)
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
