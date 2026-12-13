"""数据模型（SQLAlchemy 2.0 声明式）—— 包形态。

域：numbering

⚠️ 本文件由审计批次 C 从 `app/models.py` 机械拆出，**内容逐字未改**；
新增/修改模型请改本文件，不要再去找 `app/models.py`（已不存在）。
"""
from .base import Base
from datetime import datetime, timezone
from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint, func, text
from sqlalchemy.orm import Mapped, mapped_column
from typing import Optional

# ------------------------- 编号/编码模板（2026-09-02 批 1） -------------------------
# 13 类编号/编码（SC/PC/SO/SA/TR/PO/AR/RC/PY/CR 单据号 + CUSTOMER/SUPPLIER/MATERIAL 编码）
# 的格式配置，语义与迁移 0025 / app/numbering.py::TEMPLATE_DEFS 严格一致。
# - format 为唯一事实源（模板行缺失时 numbering.get_format 回退默认格式）；
# - is_default：出厂后从未被改动过（首登横幅「仍为默认」判定依据；一经修改置 false，
#   改回默认文本也不恢复——横幅只在「全行从未自定义」时提示一次）；
# - prefix 列仅供 {PREFIX} 槽渲染取值，属系统内置键位，不随 format 一起编辑；
# - updated_by **刻意不建 FK**（纯整数溯源）：本表保留在 seed --reset 清空清单之外
#   （与 categories/print_templates 同为「用户配置」），若建 FK→users，TRUNCATE users
#   CASCADE 会连带清空模板行，违背保留语义。
class NumberingTemplate(Base):
    __tablename__ = "numbering_templates"

    id: Mapped[int] = mapped_column(primary_key=True)
    template_key: Mapped[str] = mapped_column(String(20))
    label: Mapped[str] = mapped_column(String(50))
    prefix: Mapped[str] = mapped_column(String(20))
    format: Mapped[str] = mapped_column(String(120))
    is_default: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    updated_by: Mapped[Optional[int]] = mapped_column(Integer, default=None)  # 无 FK（见类注释）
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
        # 名称与迁移 0025 显式 DDL 一致（迁移链与 ORM 元数据同形，
        # 结构 diff 测试按约束名比对）
        UniqueConstraint("template_key", name="uq_nt_template_key"),
        # 设置页按「单据域（供货/采购/编码）」分组展示：按注册顺序 id 升序即可，无额外复合索引
        CheckConstraint(
            "format <> ''",
            name="ck_nt_format_nonempty",
        ),
    )


class NumberingTemplateAudit(Base):
    """编号模板变更审计（append-only，2026-09-02 批 1）：谁、何时、把哪类的格式改成什么。

    - 只记录 format 变更（prefix/label 为系统内置键位不可改，无需审计）；
    - actor_id → users.id（操作人恒为 user:manage 管理员；FK 无 ondelete=默认 RESTRICT，
      与 contract_permission_audit.actor_id 同策略）；
    - 查询入口并入「审计查询」中心（tab-audit → 编号规则），接口见 audits.py。
    """

    __tablename__ = "numbering_template_audit"

    id: Mapped[int] = mapped_column(primary_key=True)
    template_key: Mapped[str] = mapped_column(String(20))
    old_format: Mapped[str] = mapped_column(String(120))
    new_format: Mapped[str] = mapped_column(String(120))
    actor_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", name="fk_numbering_template_audit_actor_users")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        # 审计查询中心按「模板类」过滤是主模式：按 (template_key, id desc) 走索引
        Index("ix_nta_template_id", "template_key", "id"),
    )


# ------------------- 编号占用登记表（2026-10-29 / R-0229 P1） -------------------
class NumberAllocation(Base):
    """编号占用登记（append-only 风格）：把「号被占用」从「业务行是否存在」解耦。

    为什么需要它
    ------------
    改造前 `allocate_no` 的占用集合是**扫描业务列现存值**推导的（取最小未占用号）——
    删掉一张单据，它的号立刻变「空」，下一次分配优先补这个洞。于是「删了就回收」是
    **隐式**发生的，无法区分三种语义：
      `live`     在用（含作废但纸质已外发，仍永久占位）
      `recycled` 显式回收（只允许「未打印」且单据已删）
      `voided`   作废（仍占号，进作废簿，不可再分配）

    与打印的关系（B1 已定：**打印即外发**）
    --------------------------------------
    纸张离开系统后不可控 ⇒ 一旦 `printed_at` 有值就**永不回收**，宁可跳号。这条由
    CHECK 约束 `ck_na_recycled_not_printed` 在数据库层兜住，不靠调用方自觉。

    `static_prefix` 的用途（B2 已定：**回收不跨年**）
    ----------------------------------------------
    存的是模板渲染出的静态段（含 `{DATE}` 渲染结果）。回收候选必须按 `static_prefix`
    等值过滤，否则去年回收的号会被今年发出去 —— 与按年重置的模板直接冲突。
    """

    __tablename__ = "number_allocations"

    id: Mapped[int] = mapped_column(primary_key=True)
    # scope 键（SO/SA/TR/SC/.../CUSTOMER…），与 allocate_no 的 prefix 同义
    template_key: Mapped[str] = mapped_column(String(20), index=True)
    # 完整渲染号，如 "SO-2026-007"；全局唯一（各业务列各自 unique，渲染后不会互撞）
    rendered_no: Mapped[str] = mapped_column(String(80))
    # 渲染静态段（"SO-" / "SO-2026-"），回收候选按它过滤 —— 见类注释
    static_prefix: Mapped[str] = mapped_column(String(60))
    # 序号；批次号等「不按序分配」的登记行留 NULL（B4：批次号进册但不参与 seq）
    seq: Mapped[Optional[int]] = mapped_column(Integer, default=None)
    # 业务行 id（分配时尚未插入 ⇒ 先留空，可后补；仅溯源，不建 FK）
    doc_id: Mapped[Optional[int]] = mapped_column(Integer, default=None, index=True)
    # 非单据号类登记（如 'batch'）；单据号留空
    doc_type: Mapped[Optional[str]] = mapped_column(String(20), default=None)
    state: Mapped[str] = mapped_column(String(12), default="live", server_default=text("'live'"))
    # 打印时间：有值 = 已外发 ⇒ 永不回收（B1）
    printed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    recycled_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    # 作废时间（0103 / R-0243）：live→voided 这条边的转移时刻。
    # ⚠️ 本表在 audit.EXCLUDED_TABLES 里（自身即占用真源，不重复记审计）⇒ 没有 change_log 可反查，
    #    「什么时候作废的」只能靠本列。recycled 早有 recycled_at、voided 漏了，0097 的疏漏。
    voided_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("rendered_no", name="uq_na_rendered_no"),
        # 分配热路径：按 (静态段, 状态) 取最小回收号 / 取最大序号
        Index("ix_na_scope_state_seq", "static_prefix", "state", "seq"),
        CheckConstraint("state IN ('live','voided','recycled')", name="ck_na_state"),
        # B1 的机制化：已打印的号不可能处于 recycled（宁可跳号，不许重号）
        CheckConstraint("state <> 'recycled' OR printed_at IS NULL", name="ck_na_recycled_not_printed"),
        CheckConstraint("seq IS NULL OR seq > 0", name="ck_na_seq_positive"),
    )
