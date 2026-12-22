"""Pydantic 数据模型（请求/响应校验与序列化）—— 包形态。

域：mcp_audit（`R-0041` · MCP 检索审计，2026-09-23 新增）

⚠️ 本文件**不属**审计批次 C 的机械拆分产物（那批是把原 `app/schemas.py` 逐字拆开）；
本文件是新增域，新增/修改模型请改本文件。
"""
from .common import ORMModel
from typing import Optional
from datetime import datetime


class McpSearchAuditRead(ORMModel):
    """MCP 检索 / 取内容审计（审计查询中心 → MCP 检索，仅管理员）。

    与 `user_admin_audit` 等既有审计 Read 同构：落库字段 + 一个**仅展示用**的 `actor_name`
    （由 audits router 用 `_fill_user_names()` 回填，不落库）。
    """

    id: int
    tool: str
    query_text: Optional[str] = None
    filters: Optional[str] = None
    target_file_id: Optional[int] = None
    target_seq: Optional[int] = None
    hit_count: Optional[int] = None
    include_plaintext: bool
    actor_id: int
    actor_name: Optional[str] = None  # 操作人 username（audits router 回填，仅展示不落库）
    created_at: Optional[datetime] = None


class McpReadAuditRead(ORMModel):
    """MCP 业务只读工具审计（审计查询中心 → MCP 业务只读，仅管理员；2026-12-22）。

    与 `McpSearchAuditRead` 同构：落库字段 + 仅展示用的 `actor_name`（router 回填，不落库）。
    ⚠️ 无 `include_plaintext` —— 业务工具不做脱敏（设计 §6）。
    """

    id: int
    tool: str
    params: Optional[str] = None
    target_id: Optional[int] = None
    hit_count: Optional[int] = None
    outcome: str
    duration_ms: int
    actor_id: int
    actor_name: Optional[str] = None  # 操作人 username（audits router 回填，仅展示不落库）
    created_at: Optional[datetime] = None
