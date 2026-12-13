"""数据模型（SQLAlchemy 2.0 声明式）—— 域：审计（P4a / R-0230）。

设计要点（与 docs/DELETE_LEDGER_PLAN_2026-10-29.md §6 P4a 一致）
----------------------------------------------------------------
- `audit_tx`：**一个事务一行**，记录「谁（actor_id）、点了什么（action）、哪个请求（request_id）」。
  由通用触发器的第一次写入顺带插入（`ON CONFLICT DO NOTHING`），所以业务代码**零改动**。
- `change_log`：**一行变更一行**，存 before/after 整行 JSONB。它回答的是「改前是什么」——
  这一点金额/数量的差额事件做不到（差额只说明变了多少，不说明原值）。

为什么 `txid` 用 bigint 而不是 xid8
----------------------------------
`pg_current_xact_id()` 返回 xid8；本表把它 `::text::bigint` 存下来。理由：
ORM 侧不需要自定义类型（xid8 在 SQLAlchemy 没有内建类型），索引/比较都是普通 bigint。
xid8 是 64 位单调值，实际取值远小于 2^63，转换安全。
"""
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, Index, Integer, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class AuditTx(Base):
    """事务级审计上下文（一个事务一行）。"""

    __tablename__ = "audit_tx"

    # pg_current_xact_id()::text::bigint —— 见模块注释。
    # ⚠️ autoincrement=False 是必须的：单列 BigInteger 主键默认会被当成自增（BIGSERIAL），
    #    多出一个 audit_tx_txid_seq，与迁移建的 `BIGINT PRIMARY KEY` 产生双真源差异（实测）。
    txid: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=False)
    # 操作人；未登录 / 解码失败时为 NULL（审计尽力而为，绝不阻断业务）
    actor_id: Mapped[Optional[int]] = mapped_column(Integer, default=None, index=True)
    # 形如 "POST /supply-contracts/1/shipments"
    action: Mapped[Optional[str]] = mapped_column(String(120), default=None)
    request_id: Mapped[Optional[str]] = mapped_column(String(64), default=None)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class ChangeLog(Base):
    """行级变更（append-only）：before/after 整行快照。"""

    __tablename__ = "change_log"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    txid: Mapped[int] = mapped_column(BigInteger, index=True)
    table_name: Mapped[str] = mapped_column(String(64))
    row_key: Mapped[Optional[str]] = mapped_column(String(64), default=None)
    op: Mapped[str] = mapped_column(String(8))
    before: Mapped[Optional[dict]] = mapped_column(JSONB, default=None)
    after: Mapped[Optional[dict]] = mapped_column(JSONB, default=None)
    # 保留策略见 app/audit.py::prune（默认 90 天），故 at 必须有索引
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now(), index=True)

    __table_args__ = (
        # 追一条记录的全部历史：按 (表, 行键) 查
        Index("ix_change_log_table_row", "table_name", "row_key"),
    )


class AuditArchiveConfig(Base):
    """审计冷库归档配置（**单行表**，id 恒为 1）。P4a-5 / `R-0240`。

    语义（2026-10-30 用户拍板，0102 追加后定稿）——**三条不变式，别混为一谈**：
    1. **启用不可撤销**：`enabled_at` 只能 NULL→非空（DB 触发器兜底）；
    2. **冷库库名冻结**：`cold_db_name` 启用后不可改 —— 台账的坐标基准（换名 = 换一条归档线）；
    3. **连接地址可改**：`cold_mode` / `cold_host` / `cold_port` / `cold_user` /
       `cold_password_enc` 允许变更（运维迁移冷库、搬实例、备份恢复到新机器都需要）——
       但变更会写 `conn_changed_at`，**未重新「校验冷库」通过前拒绝继续归档**
       （`verified_at < conn_changed_at` ⇒ 400），避免"连到空库上继续搬"。

    - `hot_days`（90/180/360）**可调**：只影响后续批次的截止线，不动已归档数据；
    - 「取消」的合法形态是 **`paused_at` 暂停归档**（数据不搬回、不丢），不是关闭分库。

    ⚠️ 这张表的变更本身会被审计触发器记录（未列入 EXCLUDED_TABLES）——「谁在什么时候
       启用了分库」必须有痕，且该记录不会被归档逻辑清掉（它属于主库热数据）。
    """

    __tablename__ = "audit_archive_config"

    # 单行表：不设自增（否则会多出 sequence，与迁移/对象差分不一致，同 AuditTx.txid 的坑）
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    # 启用时刻：NULL=未启用；非空=已启用（**不可回退**）
    enabled_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    # 冷库 database 名（同实例/独立实例都用这个名字）——启用后冻结
    cold_db_name: Mapped[Optional[str]] = mapped_column(String(63), default=None)

    # ---- 冷库连接形态（0102 / 2026-10-30 用户要求「地址也放 UI」）--------------------
    #: `same_instance` = 复用主库实例与账号（只填库名）；`remote` = 独立实例（要填地址与账号）
    cold_mode: Mapped[str] = mapped_column(String(16), server_default=text("'same_instance'"))
    cold_host: Mapped[Optional[str]] = mapped_column(String(255), default=None)
    cold_port: Mapped[Optional[int]] = mapped_column(Integer, default=None)
    cold_user: Mapped[Optional[str]] = mapped_column(String(63), default=None)
    #: **Fernet 密文**（`app/secret_box.py`），绝不存明文；改名/轮换 JWT_SECRET 后解不开，
    #: 前端提示重填（`password_readable=false`）。
    cold_password_enc: Mapped[Optional[str]] = mapped_column(Text, default=None)
    #: 连接配置最近一次变更时刻（启用后改地址/账号/密码才写）；> verified_at ⇒ 必须先校验
    conn_changed_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    #: 最近一次「校验冷库」全部通过的时点（只有 ok 才写，失败不写）
    verified_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)

    # 热数据保留天数（只允许 90/180/360，可调）
    hot_days: Mapped[int] = mapped_column(Integer, server_default=text("180"))
    # 暂停归档（非取消）：非空=暂停中，不影响已归档数据
    paused_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    last_run_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    # 自动定时归档（0101）：开关 + 每天几点（0–23，服务器本地时区）；只影响"何时自动搬"，
    # 不改变不可逆语义。`last_auto_at` 用于「今天是否已自动跑过」的判据（手动执行不影响它）。
    auto_enabled: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    auto_hour: Mapped[int] = mapped_column(Integer, server_default=text("3"))
    last_auto_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    created_by: Mapped[Optional[int]] = mapped_column(Integer, default=None)
    updated_by: Mapped[Optional[int]] = mapped_column(Integer, default=None)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        server_default=func.now(),
        onupdate=lambda: datetime.now(timezone.utc),
    )

    __table_args__ = (
        CheckConstraint("id = 1", name="ck_audit_archive_config_singleton"),
        CheckConstraint("hot_days IN (90, 180, 360)", name="ck_audit_archive_hot_days"),
        CheckConstraint("auto_hour BETWEEN 0 AND 23", name="ck_audit_archive_auto_hour"),
        CheckConstraint("cold_mode IN ('same_instance', 'remote')", name="ck_audit_archive_cold_mode"),
    )


class AuditArchiveRun(Base):
    """一次归档执行/预演的台账（**只增不改**）。P4a-5 / `R-0240`。

    它是「谁在什么时候把多少审计数据搬到了哪个库」的唯一证据——归档动作本身不再被
    审计覆盖（`change_log` 的删除没有触发器记录），所以这张表必须留全：
    `cutoff`（截止线）、`range_min/range_max`（搬了哪些 id）、`rows_*`、`checksum`、
    `status`、`operator_id`、`dry_run`。
    """

    __tablename__ = "audit_archive_runs"

    id: Mapped[int] = mapped_column(primary_key=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), default=None)
    cutoff: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    range_min: Mapped[Optional[int]] = mapped_column(BigInteger, default=None)
    range_max: Mapped[Optional[int]] = mapped_column(BigInteger, default=None)
    rows_change_log: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    rows_audit_tx: Mapped[int] = mapped_column(Integer, default=0, server_default=text("0"))
    checksum: Mapped[Optional[str]] = mapped_column(String(64), default=None)
    # 这批数据搬到了哪里（**只记库名与主机**，绝不落密码）——运维迁移冷库后，
    # `/verify` 靠它判断「这批该在哪个库」；缺了它就无法区分"迁移前/迁移后"的批次。
    cold_db_name: Mapped[Optional[str]] = mapped_column(String(63), default=None)
    cold_host: Mapped[Optional[str]] = mapped_column(String(255), default=None)
    # running / success / failed / dry_run
    status: Mapped[str] = mapped_column(String(16), server_default=text("'running'"))
    dry_run: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    #: 是否由「自动定时归档」触发（手动 / 预演为 false）
    auto: Mapped[bool] = mapped_column(Boolean, server_default=text("false"))
    operator_id: Mapped[Optional[int]] = mapped_column(Integer, default=None)
    error: Mapped[Optional[str]] = mapped_column(Text, default=None)

    __table_args__ = (
        Index("ix_audit_archive_runs_started_at", "started_at"),
    )
