"""数据模型（SQLAlchemy 2.0 声明式）—— 包形态。

域：base

⚠️ 本文件由审计批次 C 从 `app/models.py` 机械拆出，**内容逐字未改**；
新增/修改模型请改本文件，不要再去找 `app/models.py`（已不存在）。
"""
"""数据模型（SQLAlchemy 2.0 声明式）。

设计要点：
- 两类合同：供货合同(supply_contracts, 面向甲方/客户) 与 采购合同(purchase_contracts, 面向供应商)
- 匹配：payment_matches 把客户收款与供应商付款对应（供需匹配表已随 P2d-2 删除）
- 数量/金额字段落库统一用 NUMERIC（精确十进制，避免二进制浮点漂移）：
  数量 NUMERIC(14,4) / 金额·单价 NUMERIC(14,2) / 税率 NUMERIC(6,4)；
  统一带 asdecimal=True —— 数据库侧精确存储，Python 侧也取回 Decimal，
  从数据访问层根除二进制浮点漂移；业务层金额/税率运算改为 Decimal 原生
  （累计器用 Decimal(0)、与 float 字面量运算处显式转 Decimal），既精确又
  避免 float 与 Decimal 混算抛 TypeError；Pydantic 的 float 字段在序列化时
  会把 Decimal 自动 coerce 为 float，对外 JSON 线格式不变
- ⚠️ 因此这些列的**类型注解一律写 Mapped[Decimal]**（不是 Mapped[float]）：
  mapped_column 已显式给出 NUMERIC，注解只服务静态检查；写成 float 会让人
  误以为运行时是 float，进而写出 `float - Decimal` 这类必抛 TypeError 的算术
  （审计 P0-1：批量调整端点正常路径 100% 500 即此因）。
- 时间字段统一 DateTime(timezone=True)（PG 落 timestamptz）
- JSON 明细列用 JSON().with_variant(JSONB(), "postgresql")，本项目仅支持 PostgreSQL，
  PG 上落为 jsonb（可索引/可查询）
"""
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import DateTime, JSON, NUMERIC
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

# 状态常量真源 = app/constants.py（R-0333）。此处 re-export，保留 `from .base import ...` 的既有路径。
from ..constants import CONTRACT_STATUSES  # noqa: F401


# ------------------------- 枚举常量（第6项：单点定义，2026-08-21） -------------------------
# CONTRACT_STATUSES 已迁至 app/constants.py（R-0333）；值逐字未变。
SHIPMENT_KINDS: tuple = ("order", "arrive")                            # 供货单据类型（下单/到货）

# ------------------------- 外键删除策略（第2轮-1，2026-08-21 显式化） -------------------------
# 全库业务外键默认 RESTRICT（PG 默认 NO ACTION，行为等价）：业务记录（合同/明细/单据/审计
# created_by 等）**绝不**因父实体删除而级联消失——父实体须先清理引用，或改「停用」。
# 删除父实体（客户/供应商/物资/用户）由对应删除端点先行业务校验（存在引用 → 400 中文），
# 并捕获 IntegrityError(23503) 兜底「前置检查后、DELETE 前」的并发 TOCTOU 窗口。
# 例外：从属子表（items/shipments/payments/collections/adjustments）用 ondelete="CASCADE"。
# 第二种例外：**审计表指向「被审计对象」的外键**用 ondelete="SET NULL"（如 user_admin_audit.target_user_id，
# 2026-09-11）：那张表要审计「删号」本身，用 RESTRICT 会让自己成为删号的阻碍（审计 append-only 不可删
# ⇒ 该用户永久删不掉）。SET NULL 保证「对象消失、痕迹留痕」，配套冗余一份对象名快照（target_username）。
# 判据：**指向操作人（actor/created_by）→ RESTRICT；指向被操作对象且该对象可能被物理删除 → SET NULL**。


class Base(DeclarativeBase):
    pass
