"""数据模型（SQLAlchemy 2.0 声明式）—— 包形态。

域：mcp_audit（`R-0041` · MCP 检索审计，2026-09-23 新增；`mcp_read_audit` · MCP 业务只读审计，
2026-12-22 新增，设计 `docs/system_design_mcp_data.md` §6 / PLAN WP2）

⚠️ 本文件**不属**审计批次 C 的机械拆分产物（那批是把原 `app/models.py` 逐字拆开）；
本文件是新增域，新增/修改模型请改本文件。
"""
from .base import Base
from datetime import datetime, timezone
from sqlalchemy import BigInteger, Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, func, text
from sqlalchemy.orm import Mapped, mapped_column
from typing import Optional

#: MCP「读内容」工具白名单 —— **唯一真源**（下面的 CheckConstraint 由它生成）。
#: `app/routers/audits.py::_VALID_MCP_TOOL` 直接**引用**本元组（不另抄一份）
#: ⇒ 加新工具只改这里，端点与约束自动跟随。
MCP_AUDIT_TOOLS: tuple = (
    "kb_search",
    "kb_search_chunks",
    "kb_resolve_entity",
    "kb_get_file",
    "kb_get_chunk",
)


class McpSearchAudit(Base):
    """MCP 检索 / 取内容审计（append-only，`R-0041`，2026-09-23）。

    覆盖 5 个「读内容」工具 —— `kb_search` / `kb_search_chunks` / `kb_resolve_entity` /
    `kb_get_file` / `kb_get_chunk`。
    （`kb_health` / `kb_list_trees` 只给健康与树清单、**不读内容** ⇒ 刻意不记。）

    为什么单独建表而不是复用既有 5 张审计表
    ----------------------------------------
    那 5 张各自审计「某类**配置/授权**的变更」（合同权限 / 资料库权限 / 编号模板 /
    调试授权 / 用户管理），动作语义是「改了什么」；而 MCP 审计回答的是完全不同的一个问题
    ——「**谁在什么时候查了什么**」（只读、高频、无 old/new 值）。硬并进任一张都会让
    那张表的语义混浊，也会让查询中心的过滤维度失效。

    三处关键取舍（刻意如此，勿照抄其它审计表）
    ------------------------------------------
    1. ``actor_id`` → ``users.id``，**FK 无 ondelete**（= 默认 RESTRICT）：与
       ``contract_permission_audit.actor_id`` / ``numbering_template_audit.actor_id``
       同策略 —— 判据「**指向操作人 → RESTRICT**」。
    2. ``query_text`` **记检索词原文**（用户 2026-09-23 拍板）。审计的核心价值就是能回答
       「谁在搜身份证号」这类越权试探；可见性由 **admin-only 端点**把住（与既有 5 张表同策略）。
       ⚠️ **只落检索词与计数，绝不落命中内容** —— 内容的可见性仍由 attachments / 清洗块的既有 ACL 决定。
    3. ``include_plaintext`` 记录**本次是否走了明文模式**（审计里最该有的一项：明文访问面）。
       取值必须来自 ``app/mcp/auth.py::plaintext_allowed(user)`` —— **不要**在这里重算，
       那样会漏掉「权限码」那一半判定。

    查询入口并入「审计查询」中心（tab-audit → MCP 检索），接口见 ``app/routers/audits.py``。
    """

    __tablename__ = "mcp_search_audit"

    id: Mapped[int] = mapped_column(primary_key=True)
    actor_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", name="fk_mcp_search_audit_actor_users")
    )
    tool: Mapped[str] = mapped_column(String(32))
    #: 检索词原文；取单个文件/块的工具没有检索词 ⇒ 空
    query_text: Mapped[Optional[str]] = mapped_column(String(500))
    #: 过滤条件摘要（tag_ids / owner_types / limit，人读用）。结构化查询需求出现时再升级为 JSONB
    filters: Mapped[Optional[str]] = mapped_column(String(300))
    #: 取单个文件/块时的目标：kb_get_file → 文件 id；kb_get_chunk → 文件 id（seq 另存）
    target_file_id: Mapped[Optional[int]] = mapped_column(Integer)
    target_seq: Mapped[Optional[int]] = mapped_column(Integer)
    #: 命中数（检索类 = 返回条数；取内容类 = 命中 1 / 未命中 0）
    hit_count: Mapped[Optional[int]] = mapped_column(Integer)
    #: 本次调用是否走了明文模式（来自 plaintext_allowed，默认脱敏 ⇒ false）
    include_plaintext: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        # 白名单 SQL **就地现算**（`MCP_AUDIT_TOOLS` 是唯一真源）。
        # ⚠️ 刻意不落成模块级常量（如 `_TOOL_CHECK_SQL`）：本仓的包完整性守卫
        #    （`tests/api/test_module_package_integrity.py`）要求「子模块里定义的每个顶层名
        #    都能在包上取到」⇒ 多一个私有常量就得跟着在 `__init__` 导出，得不偿失。
        CheckConstraint(
            "tool in (" + ", ".join("'%s'" % t for t in MCP_AUDIT_TOOLS) + ")",
            name="ck_mcp_search_audit_tool",
        ),
        # 审计查询中心按「工具」过滤是主模式：按 (tool, id desc) 走索引
        Index("ix_msa_tool_id", "tool", "id"),
        Index("ix_msa_actor_id", "actor_id", "id"),
    )


#: MCP **业务只读**工具白名单 —— **唯一真源**（CheckConstraint 与端点校验都引用它）。
#: WP2 先登记 `contract_list` / `contract_get`；WP5 追加往来/物资 3 个（迁移 0042 重建
#: `ck_mcp_read_audit_tool`）；WP6 追加仓库/资产 5 个（迁移 0043）；WP7 追加调试 2 个
#: （迁移 0044）→ 全部 12 个业务工具（见 PLAN WP8 断言）。
MCP_READ_AUDIT_TOOLS: tuple = (
    "contract_list",
    "contract_get",
    "party_search",
    "material_search",
    "material_get",
    "warehouse_stock",
    "warehouse_doc_search",
    "warehouse_doc_get",
    "asset_search",
    "asset_get",
    "commissioning_device_search",
    "commissioning_device_get",
)

#: outcome 枚举（`denied` 仅指**已通过令牌鉴权后**被权限码 / 行级 ACL / 参数校验拒绝；
#: 鉴权失败不写本表，只落日志 —— 设计 §6）。
MCP_READ_AUDIT_OUTCOMES: tuple = ("ok", "denied", "error")


class McpReadAudit(Base):
    """MCP 业务只读工具审计（append-only，2026-12-22，设计 `system_design_mcp_data.md` §6）。

    与 `mcp_search_audit` 的关系与差异
    ----------------------------------
    - 两张表服务不同的工具族：本表覆盖**业务只读**工具（`contract_*` 等 12 个，域主数据），
      `mcp_search_audit` 覆盖资料库 5 个 `kb_*` 读内容工具（既有表不变）；
    - 业务工具**不做脱敏**（用户 2026-12-22 拍板）⇒ 本表**不设 `include_plaintext` 列**；
    - 记 `params`（参数摘要，复用 `app/mcp/audit.py::audit_filters()`，上限 300）、
      `target_id`（单对象工具目标 id）、`outcome`（`ok`/`denied`/`error`）、`duration_ms`；
    - **不记录任何返回内容** —— 只记「谁、何时、调了哪个工具、带了什么参数、结果如何、要了多久」；
    - `actor_id` FK `users.id` 默认 RESTRICT、NOT NULL：**鉴权失败（无 actor）不写本表**。

    查询入口：`GET /audits/mcp-read`（admin-only，见 `app/routers/audits.py`）。
    """

    __tablename__ = "mcp_read_audit"

    id: Mapped[int] = mapped_column(primary_key=True)
    actor_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", name="fk_mcp_read_audit_actor_users")
    )
    #: 工具名（当前最长 27 字符；列宽 64 留扩展余量，契约守卫「注册工具名长度 ≤ 64」）
    tool: Mapped[str] = mapped_column(String(64))
    #: 参数摘要（人类可读串，如 `contract_type=supply limit=20`；复用 audit_filters 口径）
    params: Mapped[Optional[str]] = mapped_column(String(500))
    #: 单对象类工具的目标 id（列表类工具为空）
    target_id: Mapped[Optional[int]] = mapped_column(BigInteger)
    #: 返回条数（列表/分节工具 = 本次返回项数；单对象工具 = 1 / 0）
    hit_count: Mapped[Optional[int]] = mapped_column(Integer)
    #: 结果：ok / denied / error
    outcome: Mapped[str] = mapped_column(String(16))
    #: 本次调用耗时（毫秒）
    duration_ms: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        # 白名单 SQL 就地现算（`MCP_READ_AUDIT_TOOLS` 是唯一真源；理由同 McpSearchAudit）
        CheckConstraint(
            "tool in (" + ", ".join("'%s'" % t for t in MCP_READ_AUDIT_TOOLS) + ")",
            name="ck_mcp_read_audit_tool",
        ),
        CheckConstraint(
            "outcome in (" + ", ".join("'%s'" % o for o in MCP_READ_AUDIT_OUTCOMES) + ")",
            name="ck_mcp_read_audit_outcome",
        ),
        Index("ix_mra_tool_id", "tool", "id"),
        Index("ix_mra_actor_id", "actor_id", "id"),
    )
