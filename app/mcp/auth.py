"""MCP server 令牌校验与令牌来源解析（D-20 / 业务只读扩展，2026-12-22）。

与主应用鉴权（app/deps.py）互为镜像：
- deps.get_current_user 对 scope ∈ MCP_TOKEN_SCOPES 一律 403；get_user_bearer_or_query
  白名单 `not in (None, "media")` 一律 401 → MCP 令牌不能调业务/媒体 API；
- 本模块只接受 scope ∈ {mcp_kb:read, mcp:read} 且有合法 sub/ver → 主/媒体令牌不能进 MCP server。

令牌来源按传输硬隔离（2026-12-22）：
- streamable HTTP：只认请求头 `Authorization: Bearer <token>`，**绝不回退环境变量**；
  工具 handler 从 SDK 的 `ctx.headers` 取本条消息的 HTTP 头（不要用 middleware + contextvar：
  工具调用在会话长驻 message_router 任务里执行，看不到请求任务的 contextvar）；
- stdio：`ctx.headers is None` → 读环境变量（`MCP_TOKEN` 优先，回退兼容 `MCP_KB_TOKEN`）。

校验语义（对齐 deps.get_current_user）：
- 验签名 + exp；对外统一 401 不泄露根因，服务端日志按异常类型分流；
- 用户须存在且 is_active（停用即失效，即时生效）；
- ver 须等于 users.mcp_token_version（改密 / 重置密码 / 重置服务令牌 → version+1 → 立即失效）。

scope 分层：
- kb_* 工具：`mcp_kb:read` 与 `mcp:read` 均可；
- 业务域只读工具（contract_* 等）：必须 `mcp:read`（`require_scope`）。
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Mapping

import jwt
from sqlalchemy.ext.asyncio import AsyncSession

from .. import models
from ..permissions import MCP_PLAINTEXT_CODE, has_permission
from ..security import MCP_TOKEN_SCOPES, decode_access_token

logger = logging.getLogger("app.mcp.auth")

#: 兼容既有引用：资料库 scope。集合真源在 app/security.py::MCP_TOKEN_SCOPES。
MCP_SCOPE = "mcp_kb:read"
#: 业务域只读工具的必备 scope（须显式签发）
MCP_READ_SCOPE = "mcp:read"


class McpAuthError(Exception):
    """令牌无效（401 语义）；message 为对外提示。"""


@dataclass(frozen=True)
class McpPrincipal:
    """已鉴权的 MCP 调用人：账号 + 本次令牌 scope。"""

    user: models.User
    scope: str


def resolve_mcp_token(headers: Mapping[str, str] | None) -> str:
    """按传输方式解析令牌字符串（**HTTP 只认请求头，绝不回退 env**）。

    headers 来自 mcp SDK 的 `Context.headers`：
    - None ⇒ stdio 传输（SDK 的 headers 仅在 HTTP 传输下非空）⇒ 读环境变量
      （`MCP_TOKEN` 优先，回退兼容 `MCP_KB_TOKEN`）；
    - 非 None ⇒ HTTP 传输 ⇒ 必须带 `Authorization: Bearer <token>`，缺失 / 非 Bearer 直接拒。
    """
    if headers is None:
        token = (os.environ.get("MCP_TOKEN") or os.environ.get("MCP_KB_TOKEN") or "").strip()
        if not token:
            raise McpAuthError("MCP_TOKEN 未配置：stdio 模式请设置只读服务令牌（兼容 MCP_KB_TOKEN）")
        return token
    raw = ""
    for k, v in headers.items():
        if str(k).lower() == "authorization":
            raw = str(v or "")
            break
    if not raw.lower().startswith("bearer "):
        raise McpAuthError("MCP 请求缺少 Authorization: Bearer 令牌（HTTP 模式不回退环境变量）")
    token = raw[7:].strip()
    if not token:
        raise McpAuthError("MCP 请求缺少 Authorization: Bearer 令牌（HTTP 模式不回退环境变量）")
    return token


async def authenticate_mcp_principal(db: AsyncSession, token: str) -> McpPrincipal:
    """校验 MCP 服务令牌 → 返回 McpPrincipal（账号 + scope）；无效抛 McpAuthError。"""
    try:
        payload = decode_access_token(token)
    except jwt.ExpiredSignatureError:
        logger.info("MCP 鉴权失败：令牌已过期")
        raise McpAuthError("无效或过期的 MCP 服务令牌")
    except jwt.InvalidTokenError:
        logger.info("MCP 鉴权失败：令牌无效（签名或结构不合法）")
        raise McpAuthError("无效或过期的 MCP 服务令牌")
    except Exception:
        logger.exception("MCP 鉴权异常：解析令牌发生非预期错误（检查 JWT 配置）")
        raise McpAuthError("无效或过期的 MCP 服务令牌")

    scope = payload.get("scope")
    if scope not in MCP_TOKEN_SCOPES:
        logger.info("MCP 鉴权失败：令牌 scope 非 MCP 只读服务令牌（%r）", scope)
        raise McpAuthError("令牌类型不符：仅接受 MCP 只读服务令牌")

    try:
        user_id = int(payload.get("sub"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        logger.info("MCP 鉴权失败：载荷缺少合法 sub")
        raise McpAuthError("无效或过期的 MCP 服务令牌")

    user = await db.get(models.User, user_id)
    if user is None or not user.is_active:
        raise McpAuthError("账号不存在或已停用")
    # MCP 令牌 ver 比对 users.mcp_token_version（独立版本列，迁移 0036）：
    # 签发/重置 MCP 只 +1 该列（不影响主会话）；改密/重置密码时与 token_version 同时 +1。
    if int(payload.get("ver", 0) or 0) != int(user.mcp_token_version or 0):
        logger.info("MCP 鉴权失败：MCP 令牌版本过期（user_id=%s）", user_id)
        raise McpAuthError("服务令牌已作废（重置 MCP 令牌 / 账号改密后旧令牌失效），请重新签发")
    return McpPrincipal(user=user, scope=str(scope))


async def authenticate_mcp_token(db: AsyncSession, token: str) -> models.User:
    """兼容旧调用方：校验 MCP 令牌并只返回用户（不暴露 scope）。"""
    return (await authenticate_mcp_principal(db, token)).user


def require_scope(principal: McpPrincipal, required: str) -> None:
    """业务域只读工具门禁：scope 必须严格等于 `required`（应为 mcp:read）。"""
    if principal.scope != required:
        logger.info("MCP 鉴权失败：令牌 scope=%r 不足以调用需要 %r 的工具", principal.scope, required)
        raise McpAuthError(f"令牌范围不足：该工具需要 {required}（请重签为业务只读令牌）")


# 明文读取的权限码：**唯一真源在 `app/permissions.py`**（与 _CATALOG 同处，避免两处字面量漂移）。
PLAINTEXT_PERMISSION = MCP_PLAINTEXT_CODE


def plaintext_allowed(user: models.User) -> bool:
    """该账号的 MCP 令牌**当前**能否读到明文（含 PII）。**默认 False = 只供脱敏内容。**

    ⚠️ **双重判定**（两个条件同时满足才放行）：

    1. 具备权限码 ``mcp:plaintext``（管理员在「首页 → 用户管理 → 权限」中授予；内置 admin **默认持有**）
       —— 决定「**能不能**开」；
    2. ``users.mcp_allow_plaintext`` 为真（管理员在 MCP 令牌区打开开关）—— 决定「**是否**开」。

    为什么不是单列直通：把「能力」与「状态」分开后，**撤销权限码即自动失效**，
    管理员不必回到每个账号去清开关；反之亦然（开关误开也不会立即泄露）。

    ⚠️ 判定**每请求实时读**（`user` 是刚 DB 取的行）⇒ 改开关/改权限**下一次调用即生效**，
    不需要重签令牌、也不需要重启 MCP server。这正是把标志存 DB 而非写进 JWT claims 的目的。

    ⚠️ 调用方（`server.py` 各工具）**必须**用它来决定「取明文还是脱敏」，
    不要自己读 `user.mcp_allow_plaintext`（会漏掉权限码那一半判定）。
    """
    return bool(getattr(user, "mcp_allow_plaintext", False)) and has_permission(
        user, PLAINTEXT_PERMISSION
    )
