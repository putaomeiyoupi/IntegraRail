"""数据模型（SQLAlchemy 2.0 声明式）—— 包形态。

域：acl

⚠️ 本文件由审计批次 C 从 `app/models.py` 机械拆出，**内容逐字未改**；
新增/修改模型请改本文件，不要再去找 `app/models.py`（已不存在）。
"""
from .base import Base
from datetime import datetime, timezone
from decimal import Decimal
from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, NUMERIC, String, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column
from typing import Optional

# ------------------------- 合同级多维权限（T1） -------------------------
# 与全局权限 users.permissions（JSONB 数组）正交叠加：effective = (全局 ∪ grant) − deny。
# 两类合同 id 不全局唯一，必须带 contract_type 前缀；(contract_type, contract_id) 无原生
# FK（跨 supply_contracts / purchase_contracts 两张表），删除合同时由 service 显式级联清本表行。
class UserContractPermission(Base):
    """合同级用户权限行：把某用户在某「具体合同」上的权限码设为 grant / deny。"""

    __tablename__ = "user_contract_permission"

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    contract_type: Mapped[str] = mapped_column(String(20))  # 'supply' | 'purchase'
    contract_id: Mapped[int] = mapped_column(Integer)
    permission_code: Mapped[str] = mapped_column(String(60))
    effect: Mapped[str] = mapped_column(String(20), default="grant")  # 'grant' | 'deny'
    granted_by: Mapped[int] = mapped_column(ForeignKey("users.id"))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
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
        # 同一用户在同一合同的同一权限码只允许一行（grant/deny 二选一，靠 effect 区分）。
        UniqueConstraint(
            "user_id", "contract_type", "contract_id", "permission_code",
            name="uq_ucp_tuple",
        ),
        # 级联清权限时按 (contract_type, contract_id) 批量定位（+1 索引查询预算）。
        Index("ix_ucp_contract", "contract_type", "contract_id"),
        # 权限码必须属于对应合同类型（如 supply 合同的码必须以 'supply:' 开头）。
        CheckConstraint(
            "permission_code LIKE contract_type || ':%'",
            name="ck_ucp_code_prefix",
        ),
        CheckConstraint(
            "contract_type IN ('supply', 'purchase')",
            name="ck_ucp_type",
        ),
        CheckConstraint(
            "effect IN ('grant', 'deny')",
            name="ck_ucp_effect",
        ),
    )


class ContractPermissionAudit(Base):
    """合同级权限变更审计：grant / revoke / cascade_delete 全程留痕。"""

    __tablename__ = "contract_permission_audit"

    id: Mapped[int] = mapped_column(primary_key=True)
    actor_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    target_user_id: Mapped[int] = mapped_column(ForeignKey("users.id"))
    contract_type: Mapped[str] = mapped_column(String(20))
    contract_id: Mapped[int] = mapped_column(Integer)
    permission_code: Mapped[Optional[str]] = mapped_column(String(60), default=None)
    action: Mapped[str] = mapped_column(String(20))  # 'grant' | 'revoke' | 'cascade_delete'
    effect: Mapped[Optional[str]] = mapped_column(String(20), default=None)  # 'grant' | 'deny'
    source: Mapped[Optional[str]] = mapped_column(String(20), default=None)  # 'matrix' | 'contract_tab' | 'api'
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        # 🔴 P2 索引（审计 2026-10-02 的 P2 清单 / 迁移 0070）：本表此前**零索引**，
        # 而审计查询中心 `GET /audits/contract-permissions` 按 (contract_type, contract_id)
        # 过滤 + `ORDER BY id DESC` 分页 ⇒ 表随授权变更累积（append-only）后必然全表扫 + 排序。
        # 末列 `id` 让 `ORDER BY id DESC` 走索引反向扫描。
        # ⚠️ 刻意**不**给 `action` 单配索引：三个过滤条件任意组合都可能命中
        #   （含「一个都不给、只排 id DESC」的纯分页形态），单列索引在别的条件已用掉时
        #   用不上、只增写入成本。若将来 `action` 成为主要维度，再补 `(action, id)`。
        # ⚠️ 命名刻意**不叫** `ix_cpa_contract`：本文件已有 `ix_ucp_contract`
        #   （user_contract_permission 表的 (contract_type, contract_id)），
        #   两名只差一个中缀极易看混 —— 这正是迁移注释里记的同一理由。
        Index("ix_cpa_contract_type_id", "contract_type", "contract_id", "id"),
        CheckConstraint(
            "contract_type IN ('supply', 'purchase')",
            name="ck_cpa_type",
        ),
        CheckConstraint(
            "action IN ('grant', 'revoke', 'cascade_delete')",
            name="ck_cpa_action",
        ),
        CheckConstraint(
            "source IS NULL OR source IN ('matrix', 'contract_tab', 'api')",
            name="ck_cpa_source",
        ),
    )


class RoundingAdjustment(Base):
    """尾差补差审计（2026-08-31 排期 A-1 形态 2）：记录每次对账动作的补差位置与金额。

    - 合同总额 = round(Σ 明细精确金额, 2)（HALF_UP）与 Σ(明细 line_amount) 可能差 ±0.01，
      reconcile_rounding() 把尾差落库到**末行**（id 最大）的 rounding_adj 列，并在此留痕；
    - owner_type 同合同类型（'supply' / 'purchase'）；owner_id 为合同 id；
    - line_table / line_id 为被补差明细行；total_amount 为对账后的合同总额；
    - lines_sum 为对账前 Σ(明细展示金额)；diff 为本次补差量（±0.01，含对历史补差的修正）；
    - adjusted_amount 为末行调整后的展示金额（line_amount + rounding_adj）；
    - append-only：只 INSERT，不 UPDATE / DELETE；created_by 为触发写路径的用户。
    """

    __tablename__ = "rounding_adjustments"

    id: Mapped[int] = mapped_column(primary_key=True)
    owner_type: Mapped[str] = mapped_column(String(20))          # 'supply' | 'purchase'
    owner_id: Mapped[int] = mapped_column(Integer)               # 合同 id
    line_table: Mapped[str] = mapped_column(String(30))          # 'supply_items' | 'purchase_items'
    line_id: Mapped[int] = mapped_column(Integer)                # 末行 id
    total_amount: Mapped[Decimal] = mapped_column(NUMERIC(14, 2, asdecimal=True))   # 对账后合同总额
    lines_sum: Mapped[Decimal] = mapped_column(NUMERIC(14, 2, asdecimal=True))      # 对账前明细展示合计
    diff: Mapped[Decimal] = mapped_column(NUMERIC(14, 2, asdecimal=True))           # 本次补差量
    adjusted_amount: Mapped[Decimal] = mapped_column(NUMERIC(14, 2, asdecimal=True))  # 末行调整后展示金额
    created_by: Mapped[Optional[int]] = mapped_column(
        ForeignKey("users.id", name="fk_rounding_adjustments_created_by_users"), default=None
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        # 复合索引（与迁移 0022 一致）：按 owner_type + owner_id 联合查询是对账审计的主模式
        Index("ix_rounding_adjustments_owner", "owner_type", "owner_id"),
        CheckConstraint(
            "owner_type IN ('supply', 'purchase')",
            name="ck_ra_type",
        ),
    )
