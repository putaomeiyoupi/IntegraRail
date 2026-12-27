"""应用级配置（通用 key-value 表）。

用途与设计见 ``docs/embedding-service-setup.md`` §5.3。**配置优先级**：

    DB（本表） > 环境变量 > 内置默认

这样「使用者可在界面上自行切换 embedding 服务（如本机 LM Studio → 群晖 TEI）」，
无需改 compose 并重启容器。

⚠️ **为什么用通用 key-value 而非专用表**：配置项会随功能增加，专用表每加一项都要写迁移。
代价是**类型不安全** —— 解析与兜底默认值由读取方负责（如 ``app/ingest/embed.py``）。

⚠️ ``value`` 为 NULL 的语义是「**该键未被 DB 覆盖**」⇒ 读配置时**回落到环境变量**；
这与「显式设为空串」（覆盖为空值）有本质区别，故**不设 NOT NULL**。

⚠️ 本表属**纯配置**：与 ``print_templates`` / ``numbering_templates`` 同类，
**不登记进 ``seed.py::_RESET_TABLES``** —— ``--reset`` 清掉后 seed **无法重建**。
⚠️ **为让这个承诺真正成立**，``updated_by`` 刻意**不建 FK**（2026-09-22，``R-0088``）——
否则 ``TRUNCATE ... users ... CASCADE`` 会把本表整表连带清空，理由见下方字段注释。
"""
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy import DateTime, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from .base import Base


class AppSetting(Base):
    """通用配置键值对（设计说明见模块 docstring）。"""

    __tablename__ = "app_settings"

    # 配置键，如 ``embedding.api_base``。用点分命名空间避免不同模块键名相撞。
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    # 配置值（字符串；结构化值由读取方自行解析）。NULL = 未覆盖 ⇒ 回落环境变量。
    value: Mapped[Optional[str]] = mapped_column(Text, default=None)
    # B5-01：onupdate 必须 Python 端可调用（SQL 表达式 func.now() 会让 ORM 在 UPDATE 后
    #   把该列标为过期，expire_on_commit=False + asyncpg 回读触发 MissingGreenlet → 500；
    #   与同批其它模型统一口径）。server_default 仍为 DDL 默认，不涉及迁移。
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(),
        onupdate=lambda: datetime.now(timezone.utc),
    )
    # ⚠️ **本条列为「纯整数溯源」，刻意不建 FK**（2026-09-22 拍板，`R-0088`）。
    #    原实现建了 `FK → users(id) ON DELETE SET NULL` 并注释「删掉某个用户不该连带丢掉
    #    整个系统的 embedding 配置」—— **意图是对的，但选的机制盖不住 `TRUNCATE`**：
    #    `TRUNCATE ... CASCADE` **不走行级 `ON DELETE` 动作**，而是直接把引用表**整表清空**。
    #    而 `users` 在 `seed.py::_RESET_TABLES` 内 ⇒ 执行 `python -m app.seed --reset` 时
    #    `app_settings` 的**全部 AI 服务配置会被清掉**（实测 19 行 → 0，事务内执行同形语句
    #    后 ROLLBACK 校验），与上面那句注释**正好相反**，而且**不报错**。
    #    ⇒ 摘掉 FK。这与本仓**既有定论**一致 —— 早期 `init_db` 中
    #      `numbering_templates.updated_by` 的注释原话：「**刻意不建 FK**（纯整数溯源）……
    #      **若建 FK→users，TRUNCATE users CASCADE 会连带清空模板行**」。
    #      `app_settings`（迁移 0052）晚于它，是**重踩了同一个坑**。
    #    ⇒ 代价：失去「DB 级保证 updated_by 指向真实用户」。但该列本就 nullable、**只用于溯源**，
    #      且 `--reset` 清空 users 后必然留下悬空 id —— 这正是既有约定早已接受的代价。
    updated_by: Mapped[Optional[int]] = mapped_column(default=None)
