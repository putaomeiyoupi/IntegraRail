"""MCP 业务只读工具的统一上下文与执行包装（PLAN WP3 / 设计 §4.2 / §6）。

一次业务工具调用的完整链路（**唯一入口**，各域工具不得各自重写）：

1. **鉴权**：按传输取令牌（HTTP 仅 `ctx.headers` 的 `Authorization: Bearer`，stdio 读 env），
   校验签名 / scope 集合 / `is_active` / `mcp_token_version` → `McpPrincipal`；
   ⚠️ 鉴权失败（401 语义：缺令牌 / 过期 / 作废 / 停用 / scope 不在允许集合）**不写审计表**
   （无合法 actor），只把 `McpAuthError` 转成 `ToolError` 回传客户端；
2. **scope 门禁**：`require_scope(principal, "mcp:read")` —— 通过鉴权但 scope 不足
   （`mcp_kb:read` 冒充业务令牌）记 `denied`（已认证、有 actor，属权限门禁拒绝）；
3. **执行**：业务函数可做参数校验 / 行级 ACL。校验失败或行级不可见一律 `raise deny(...)`
   / `not_found_or_denied()`（`ToolDenied`），审计记 `denied`；
   未预期异常记 `error` 后原样抛出（由 SDK 报工具执行失败）；
4. **审计**：无论 `ok` / `denied` / `error`，`finally` 里落一行 `mcp_read_audit`
   （`app/mcp/audit.py::record_read_audit`，自带 commit、**不吞异常**）。
   `params` 摘要走 `audit_filters()`（上限 300）；**绝不记录返回内容**。

分页与统一约定（设计 §5.2）：
- `page_envelope(items, total, limit, offset, notes=None)` →
  `{items, total, limit, offset, has_more, next_offset[, notes]}`；
  `total` 必须是**权限过滤后**的条数（不泄露不可见数据的存在性）；
- `validate_limit`：`1..100`，默认 20；`validate_offset`：`>= 0`；
  越界按参数校验失败处理（`ToolDenied` → `denied`）；
- `not_found_or_denied()`：不可见对象与不存在对象**同一文案**「不存在或无权访问」，防枚举。
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Awaitable, Callable, Mapping, NoReturn, Optional

from mcp.server.mcpserver.exceptions import ToolError

from ..database import SessionLocal
from .audit import audit_filters, record_read_audit
from .auth import (
    McpAuthError,
    McpPrincipal,
    authenticate_mcp_principal,
    require_scope,
    resolve_mcp_token,
)

#: 业务工具必需的 scope（`mcp:read`；`kb_*` 两 scope 均可，见 server.py）
BUSINESS_SCOPE = "mcp:read"

DEFAULT_LIMIT = 20
MIN_LIMIT = 1
MAX_LIMIT = 100

#: 统一「不可见 = 不存在」文案（防枚举，设计 §5.2）
NOT_FOUND_OR_DENIED = "不存在或无权访问"


class ToolDenied(ToolError):
    """已通过令牌鉴权后，被权限码 / 行级 ACL / 参数校验拒绝（审计 `outcome=denied`）。

    继承 `ToolError`：消息会原样回传给 MCP 客户端并保持 `isError=true` 语义
    （不经 SDK 的通用 `<name> failed` 包装，客户端能看到可操作的原因）。
    """


def deny(message: str) -> NoReturn:
    """参数校验 / 权限门禁拒绝（抛 `ToolDenied`，由包装层记 `denied` 并转 `ToolError`）。"""
    raise ToolDenied(message)


def not_found_or_denied() -> NoReturn:
    """目标不存在或当前账号无权访问 —— **同一文案**，防枚举。"""
    raise ToolDenied(NOT_FOUND_OR_DENIED)


def validate_limit(limit: Any, *, name: str = "limit") -> int:
    """分页上限校验：必须是 `1..100` 的整数（越界 → `ToolDenied`，不静默夹取）。"""
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise ToolDenied(f"{name} 必须是 {MIN_LIMIT}..{MAX_LIMIT} 的整数")
    if limit < MIN_LIMIT or limit > MAX_LIMIT:
        raise ToolDenied(f"{name} 必须在 {MIN_LIMIT}..{MAX_LIMIT} 之间")
    return limit


def validate_offset(offset: Any, *, name: str = "offset") -> int:
    """分页偏移校验：必须是 >= 0 的整数（越界 → `ToolDenied`）。"""
    if isinstance(offset, bool) or not isinstance(offset, int):
        raise ToolDenied(f"{name} 必须是 >= 0 的整数")
    if offset < 0:
        raise ToolDenied(f"{name} 必须 >= 0")
    return offset


def page_envelope(
    items: list,
    total: int,
    limit: int,
    offset: int,
    notes: Optional[list[str]] = None,
) -> dict:
    """标准分页返回包（设计 §5.2）：`next_offset` 为下一页起点，无更多时为 `None`。"""
    has_more = offset + len(items) < total
    out: dict[str, Any] = {
        "items": items,
        "total": total,
        "limit": limit,
        "offset": offset,
        "has_more": has_more,
        "next_offset": (offset + limit) if has_more else None,
    }
    if notes:
        out["notes"] = list(notes)
    return out


@dataclass
class McpContext:
    """一次业务工具调用内的上下文（鉴权结果 + 会话 + 审计元数据）。"""

    principal: McpPrincipal
    headers: Optional[Mapping[str, str]]
    db: Any
    params: dict[str, Any] = field(default_factory=dict)
    #: 单对象类工具的目标 id（列表类工具为 None）
    target_id: Optional[int] = None
    #: 返回条数（由实现填充；列表类 = 权限过滤后总数 / 本次响应条目数）
    hit_count: Optional[int] = None

    @property
    def user(self):
        return self.principal.user

    @property
    def scope(self) -> str:
        return self.principal.scope


async def run_business_tool(
    tool_name: str,
    *,
    headers: Optional[Mapping[str, str]],
    params: Mapping[str, Any],
    fn: Callable[[McpContext], Awaitable[dict]],
) -> dict:
    """业务只读工具统一包装：鉴权 → scope 门禁 → 执行 → 审计（`ok`/`denied`/`error`）。"""
    started = time.perf_counter()
    async with SessionLocal() as db:
        try:
            token = resolve_mcp_token(headers)
            principal = await authenticate_mcp_principal(db, token)
        except McpAuthError as exc:
            # 鉴权失败：没有合法 actor，不写审计表（设计 §6）
            raise ToolError(str(exc)) from exc

        ctx = McpContext(
            principal=principal,
            headers=headers,
            db=db,
            params=dict(params or {}),
        )
        # B5-06：rollback 会把 ORM 对象的属性全部过期（再读触发同步 IO ⇒ MissingGreenlet），
        # 所以审计要用的纯值在这里先快照下来（actor 只需 id）。
        actor = SimpleNamespace(id=int(principal.user.id))
        outcome = "ok"
        try:
            require_scope(principal, BUSINESS_SCOPE)
            result = await fn(ctx)
        except (ToolDenied, McpAuthError) as exc:
            outcome = "denied"
            raise ToolError(str(exc)) from exc
        except Exception:
            outcome = "error"
            raise
        else:
            return result
        finally:
            # B5-06：fn 抛 DB 错误后会话可能已 aborted ⇒ 先回滚再写审计（否则 PendingRollbackError
            #   掩盖原异常、且 outcome=error 行永远写不进去）
            if outcome == "error":
                try:
                    await db.rollback()
                except Exception:  # noqa: BLE001
                    pass
            duration_ms = max(0, int(round((time.perf_counter() - started) * 1000)))
            await record_read_audit(
                db,
                actor=actor,  # type: ignore[arg-type]  # 只需要 actor.id（见上：rollback 后不能读 ORM 属性）
                tool=tool_name,
                params=audit_filters(**ctx.params),
                target_id=ctx.target_id,
                hit_count=ctx.hit_count,
                outcome=outcome,
                duration_ms=duration_ms,
            )
