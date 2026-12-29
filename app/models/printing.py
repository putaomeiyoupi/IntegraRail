"""数据模型（SQLAlchemy 2.0 声明式）—— 包形态。

域：printing

⚠️ 本文件由审计批次 C 从 `app/models.py` 机械拆出，**内容逐字未改**；
新增/修改模型请改本文件，不要再去找 `app/models.py`（已不存在）。
"""
from .base import Base
from datetime import datetime, timezone
from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Integer, String, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column
from typing import Optional

class PrintTemplate(Base):  # 打印模板（打印管理-模板编辑，2026-08-25 新增）
    """套打/打印模板：designer 导出的 JSON（zones/paper/style 等，**不含底图**）存 config；
    底图经 storage.py 存文件，bg_key 指向逻辑键，渲染端用 /uploads/{bg_key}?token= 读取。
    form=supply|purchase；print_content=order/arrival/transfer/pricing_log/collection/payment/qty_adjust。
    is_default 在 (form, print_content) 内唯一（每类打印内容一个默认模板）。"""
    __tablename__ = "print_templates"
    __table_args__ = (
        # 与迁移 0018 的 ix_print_templates_form_content 保持一致（form+print_content 复合索引）
        Index("ix_print_templates_form_content", "form", "print_content"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    form: Mapped[str] = mapped_column(String(20))
    print_content: Mapped[str] = mapped_column(String(40))
    name: Mapped[str] = mapped_column(String(100))
    config: Mapped[dict] = mapped_column(JSONB, default=dict, server_default=text("'{}'::jsonb"))
    bg_key: Mapped[Optional[str]] = mapped_column(String(255), default=None)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False, server_default=text("false"))
    # 2026-12-28（走查 M-18 / 迁移 0046）：软停用 —— 停用后打印页不再可选（历史 print_logs 引用仍可追溯）
    is_active: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    created_by: Mapped[Optional[int]] = mapped_column(Integer, default=None, index=True)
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


class PrintLog(Base):  # 打印日志（2026-08-26 新增：二维码签名 + 打印审计，append-only）
    """每次「打印单据」生成签名二维码时落一条日志：谁在何时打印了哪张单。

    - qr_content 存签名 payload（合同号|单号|账号|时间到秒|4位随机数），纸面二维码与
      系统日志可对照（将来小程序扫码可反查"该码在系统里是否真实存在"）。
    - 只增不删（审计表）：不设 updated_at，不进 0013 的 updated_at 触发器清单。
    """
    __tablename__ = "print_logs"
    __table_args__ = (
        Index("ix_print_logs_contract", "contract_type", "contract_id"),
        Index("ix_print_logs_created_at", "created_at"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    contract_type: Mapped[str] = mapped_column(String(10))   # supply | purchase
    contract_id: Mapped[int] = mapped_column(Integer)
    print_content: Mapped[str] = mapped_column(String(40))   # order/arrival/transfer/...
    record_no: Mapped[Optional[str]] = mapped_column(String(80), default=None, index=True)  # 单号（如 SO-xxx/RC-xxx）
    # ↑ index=True（2026-10-29，R-0228）：删除前的「是否已打印」守卫按单号查本表，
    #   打印日志会随使用增长，避免每次删除都全表扫。
    template_id: Mapped[Optional[int]] = mapped_column(Integer, default=None)
    qr_content: Mapped[str] = mapped_column(String(400))     # 签名 payload（不含签名段）
    # ---- 多记录合并套打（2026-09-28，R-0163）----
    batch_no: Mapped[Optional[str]] = mapped_column(String(40), default=None, index=True)  # 打印批次号（PB-…）
    record_count: Mapped[int] = mapped_column(Integer, default=1, server_default=text("1"))  # 本次打印含几条
    created_by: Mapped[Optional[int]] = mapped_column(Integer, default=None)     # 打印人（用户 id）
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PrintBatch(Base):  # 打印批次（多记录合并套打，2026-09-28 新增，`R-0163` 阶段2）
    """**一次「打印」动作 = 一个批次**：可能只含 1 条单据（单条打印，向后兼容），也可能含多条（合并套打）。

    为什么必须独立建表：二维码改「整单合并**一枚**」后，payload 里不再有单条单号
    （`R-0165` / `R-0166` 决策），逐条追溯只能靠「批次 → 各条记录」的映射保住 ——
    单靠 `print_logs` 一行（一次打印一行）做不到。

    append-only（与 `print_logs` 同族）：**不设 `updated_at`、不进 0013 的触发器清单**。
    """
    __tablename__ = "print_batches"
    __table_args__ = (
        Index("ix_print_batches_contract", "contract_type", "contract_id"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    batch_no: Mapped[str] = mapped_column(String(40), unique=True)   # PB-YYYYMMDD-HHMMSS-XXXX（服务端生成）
    contract_type: Mapped[str] = mapped_column(String(10))            # supply | purchase
    contract_id: Mapped[int] = mapped_column(Integer)
    print_content: Mapped[str] = mapped_column(String(40))
    template_id: Mapped[Optional[int]] = mapped_column(Integer, default=None)
    record_count: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    created_by: Mapped[Optional[int]] = mapped_column(Integer, default=None, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class PrintBatchRecord(Base):  # 批次内的单条单据（逐条追溯，2026-09-28 新增）
    """批次 ↔ 单号 的明细行。`seq` 从 1 起 ＝ **前端勾选顺序**（第 k 组读第 k 条勾选的记录）。"""
    __tablename__ = "print_batch_records"
    __table_args__ = (
        Index("ix_print_batch_records_batch", "batch_id"),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    batch_id: Mapped[int] = mapped_column(
        ForeignKey("print_batches.id", ondelete="CASCADE", name="fk_print_batch_records_batch_id")
    )
    seq: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    # index=True（2026-10-29，R-0228）：合并套打时单号只落在本表（print_logs.record_no 为 NULL），
    # 删除守卫必须按单号查这里，故建索引。
    record_no: Mapped[Optional[str]] = mapped_column(String(80), default=None, index=True)
