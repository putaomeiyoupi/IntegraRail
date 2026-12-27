"""FastAPI 依赖：解析当前登录用户。"""
import logging

import jwt
from fastapi import Depends, HTTPException, Query, Request, status
from fastapi.security import OAuth2PasswordBearer
from sqlalchemy.ext.asyncio import AsyncSession

from .database import get_db
from .security import decode_access_token, MCP_TOKEN_SCOPES
from . import models

logger = logging.getLogger(__name__)

oauth2_scheme = OAuth2PasswordBearer(tokenUrl="auth/login")


async def get_current_user(
    token: str = Depends(oauth2_scheme),
    db: AsyncSession = Depends(get_db),
) -> models.User:
    """解析 Bearer 令牌并返回对应的在岗用户。

    对外一律返回 401（不泄露「令牌是过期了、伪造了，还是服务端配置错了」），但**服务端
    必须能从日志里区分根因**——此前所有异常都被同一个 ``except Exception`` 吞掉且不打日志，
    于是「JWT_SECRET 配错 / 算法不支持」这类配置事故，在现象上与用户令牌过期完全一致，
    只能靠猜。故此处按异常类型分流：可预期的凭证问题记 INFO，配置/未知异常记 ERROR 带栈。
    """
    credentials_exc = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="无效或过期的登录凭证",
        headers={"WWW-Authenticate": "Bearer"},
    )
    stale_token_exc = HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="凭证已失效，请重新登录",
        headers={"WWW-Authenticate": "Bearer"},
    )
    try:
        payload = decode_access_token(token)
    except jwt.ExpiredSignatureError:
        logger.info("鉴权失败：令牌已过期")
        raise credentials_exc
    except jwt.InvalidTokenError:
        # 签名不匹配 / 结构损坏 / 算法不符：既可能是伪造，也可能是 JWT_SECRET 被改过。
        logger.info("鉴权失败：令牌无效（签名或结构不合法）")
        raise credentials_exc
    except Exception:
        # 走到这里基本只剩服务端配置问题（如 jwt_algorithm 填了不支持的值、
        # jwt_secret 为空）。对外仍是 401，但服务端日志必须留下完整栈以便定位。
        logger.exception("鉴权异常：解析令牌时发生非预期错误，请检查 JWT 相关配置")
        raise credentials_exc

    # B1-03：载荷结构校验放在 try **之外** —— 以前 `raise credentials_exc` 被上面的
    #   `except Exception` 接住，坏令牌（缺 sub / sub 非整数）被记成 ERROR 栈（像服务端故障），
    #   实际只是 401 凭证问题，应记 INFO 且不打栈。
    # R-0320：payload 缺 sub 时 int(None) 抛 TypeError ⇒ 500（本应是 401）。
    _sub = payload.get("sub")
    if _sub is None:
        logger.info("鉴权失败：令牌载荷缺少 sub")
        raise credentials_exc
    try:
        user_id = int(_sub)
    except (TypeError, ValueError):
        logger.info("鉴权失败：令牌载荷的 sub 不是整数")
        raise credentials_exc

    # 方案 B（媒体令牌 scope 断言）：媒体专用令牌只能走媒体通道
    # （get_user_bearer_or_query → /uploads 与 /api/qr/*），不得调用任何业务 API。
    # 即使令牌本身签名合法、未过期、ver 一致，scope=media 一律 403——防止
    # 「短时效低价值令牌」被当主令牌使用（它进过 URL，泄露面更大）。
    if payload.get("scope") == "media":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="媒体令牌不能用于 API 调用",
        )
    # D-20：MCP 只读服务令牌（scope ∈ MCP_TOKEN_SCOPES：mcp_kb:read / mcp:read）
    # 只能被 MCP server（app/mcp/auth.py）消费，业务 API 一律拒绝 —— 双方向合围，令牌不可跨用。
    # ⚠️ 新增 MCP scope 时必须同步进 app/security.py::MCP_TOKEN_SCOPES（本处按集合判定，
    #    漏加会表现为「新 MCP 令牌可调业务 API」；守卫 tests/api/test_mcp_scope_matrix.py）。
    if payload.get("scope") in MCP_TOKEN_SCOPES:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="MCP 服务令牌不能用于 API 调用",
        )

    user = await db.get(models.User, user_id)
    if user is None or not user.is_active:
        raise credentials_exc
    # 令牌版本比对：改密 / 管理员重置密码会把 users.token_version +1，使此前签发的
    # 全部令牌立即作废。缺省 0 兼容两类情况：升级前签发的、payload 中不带 "ver" 的老令牌，
    # 以及库内 token_version 仍为默认 0 的存量用户——两者都判定为有效，升级无需重新登录。
    if int(payload.get("ver", 0) or 0) != int(user.token_version or 0):
        logger.info("鉴权失败：令牌版本过期（user_id=%s），密码变更后旧会话已失效", user_id)
        raise stale_token_exc
    return user


async def get_user_bearer_or_query(
    request: Request,
    token: str | None = Query(
        default=None,
        description="JWT 令牌（兼容前端 <img>/<a> 标签不带 Authorization 头）",
    ),
    db: AsyncSession = Depends(get_db),
) -> models.User:
    """「Bearer 头优先、?token= 兜底」双通道登录依赖（媒体端点专用，主/媒体令牌皆可）。

    前端 ``<img src="/api/...">`` / ``<a href="/api/...">`` 不会带 ``Authorization`` 头，
    故除 ``Authorization: Bearer <jwt>`` 外，允许通过 ``?token=<jwt>`` 查询参数传令牌，
    使已登录用户（含前端 img 带参）可访问；未登录直接 401。与 /uploads 的
    ``require_upload_auth``（main.py）逻辑一致，统一收敛在本模块避免循环依赖。

    ⚠️ 本依赖**仅限媒体端点**（/uploads、/api/qr/*）使用：主令牌与媒体令牌
    （``scope="media"``，见 ``security.create_media_token``）均放行，**其余 scope 白名单
    外一律 401**（含 MCP 服务令牌 ``mcp_kb:read``，见下方 scope 断言）。业务端点一律走
    ``get_current_user``（Bearer 头 only + 媒体令牌 403），两方向合围后媒体令牌
    的可达面被严格限定在只读媒体资源。对外一律 401，不泄露具体原因。
    """
    raw: str | None = None
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        raw = auth[7:].strip()
    if not raw and token:
        raw = token
    if not raw:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="未登录")
    try:
        payload = decode_access_token(raw)
        _sub = payload.get("sub")
        if _sub is None:
            raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="令牌缺少 sub")
        user_id = int(_sub)
    except HTTPException:
        raise
    except Exception as e:
        # 🔴 审计 P6 B-4（2026-10-03）：原先把 `db.get` 也裹在这个裸 `except Exception` 里
        #   ⇒ **DB 故障（连接断/超时/权限错）被伪装成 401「未登录」**：
        #   ① 排障方向被带偏（用户与前端都会去查「登录过期」，而真因在 DB）；
        #   ② 前端收到 401 会**清登录态并跳登录页** ⇒ 一次 DB 抖动把所有人踢出系统。
        # ⇒ 拆成两段：**令牌解析**失败才 401（那是真的「未登录」）；
        #   **DB 查询**失败一律**上抛**，交给 `app/exception_handlers.py::_db_error_handler`
        #   按 sqlstate 分派（57014/08/57P01/57P03 → 503 DB 暂不可用），语义与全局一致。
        logger.exception("解析访问令牌失败（按 401 处理）：%s", e)
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="未登录")
    # ⚠️ 这一行**故意不在** try 里：DB 故障必须走到 _db_error_handler（503），
    #   而**不是**被当成 401。
    user = await db.get(models.User, user_id)
    if user is None or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="未登录")
    # 令牌版本比对：改密 / 管理员重置密码会把库内 token_version +1，使旧会话立即失效
    if int(payload.get("ver", 0) or 0) != int(user.token_version or 0):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="未登录")
    # v2.6 S1（评审 §3.2 A / P0-1）：媒体通道只接受「主令牌（无 scope）」与「媒体令牌
    #   （scope="media"）」，其余 scope **一律拒绝**——含 MCP 服务令牌 scope="mcp_kb:read"。
    #
    #   ⚠️ 必须用**白名单**（`not in (None, "media")`）而非黑名单（`== "mcp_kb:read"`）：
    #   MCP 令牌签发时 ver 取自 users.mcp_token_version（迁移 0036 独立版本列），而本函数
    #   比对的是 users.token_version；签发/重置 MCP 只 +1 前者、改密两者 +1，存在版本号
    #   偏移窗口——已作废的 365 天 MCP 令牌可通过 ?token= 取 /uploads 资料库附件。黑名单
    #   只能封当前已知的那一族；将来新增第四族 scope 时**默认被放行**，会重演本次缺口。
    #   白名单保证「新 scope 默认拒（fail-closed）」，无需回头改这里。
    #   回归守卫：tests/api/test_mcp_media_channel.py（P0-1 补，勿删）。
    if payload.get("scope") not in (None, "media"):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="未登录")
    return user
