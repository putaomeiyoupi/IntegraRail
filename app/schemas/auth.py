"""Pydantic 数据模型（请求/响应校验与序列化）—— 包形态。

域：auth

⚠️ 本文件由审计批次 C 从 `app/schemas.py` 机械拆出，**内容逐字未改**；
新增/修改模型请改本文件，不要再去找 `app/schemas.py`（已不存在）。
"""
from ..security import validate_password_policy
from .common import MIN_PASSWORD_LENGTH, _PASSWORD_POLICY_HELP, _check_password_policy
from pydantic import BaseModel, Field, field_validator
from datetime import datetime
from typing import Literal, Optional

# ------------------------- 认证 -------------------------
class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"
    # 方案 B（?token= 传参安全收口）：与主令牌一同签发的媒体专用令牌，
    # scope="media"、默认 5 分钟，仅可访问 /uploads 与 /api/qr/*。
    media_token: Optional[str] = None
    media_expires_in: Optional[int] = None  # 秒
    # R-0146 A1：**本次登录之前**那一次成功登录（= 前端要提示的「上次登录」）。
    # ⚠️ 语义是「上一次」而非「最近一次」—— 写入发生在本次登录，所以服务端必须在**覆盖前**取出再返回。
    # ⚠️ 首次登录 / 存量账号为 None ⇒ 前端按「首次登录」呈现，不要显示成 1970。
    prev_login_at: Optional[datetime] = None
    prev_login_ip: Optional[str] = None


class MediaTokenOut(BaseModel):
    """媒体令牌换新响应（POST /auth/media-token，主令牌鉴权）。"""
    media_token: str
    media_expires_in: int  # 秒


class McpTokenIssueIn(BaseModel):
    """MCP 服务令牌签发请求体（POST /users/{id}/mcp-token，user:manage）。"""
    expires_days: Optional[int] = Field(
        default=None, ge=1, le=3650, description="有效期天数；缺省取服务端默认（90）"
    )
    scope: Literal["mcp_kb:read", "mcp:read"] = Field(
        default="mcp_kb:read",
        description=(
            "令牌范围（默认 mcp_kb:read 不变，不静默扩权）："
            "mcp_kb:read=仅资料库检索；mcp:read=资料库 + 业务域只读（须显式选择）"
        ),
    )


class McpTokenOut(BaseModel):
    """MCP 服务令牌签发响应。

    令牌**只展示一次**（服务端不存明文）；遗失/续期走同一端点重签
    （version+1 全废旧令牌后发新令牌）。"""
    mcp_token: str
    expires_days: int
    note: str = "该令牌仅展示一次，请立即保存到 MCP 客户端配置；遗失或需续期请重新签发"


class LoginRequest(BaseModel):
    username: str
    password: str


class PasswordResetIn(BaseModel):
    """管理员重置他人密码（POST /users/{id}/reset-password），无需原密码。"""
    new_password: str = Field(min_length=MIN_PASSWORD_LENGTH, description=_PASSWORD_POLICY_HELP)

    @field_validator("new_password")
    @classmethod
    def _v_new_password(cls, v: str) -> str:
        return _check_password_policy(v)


class PasswordChangeIn(BaseModel):
    """本人修改密码（POST /auth/change-password），必须校验原密码。"""
    old_password: str = Field(min_length=1)
    new_password: str = Field(min_length=MIN_PASSWORD_LENGTH, description=_PASSWORD_POLICY_HELP)

    @field_validator("new_password")
    @classmethod
    def _reject_same_password(cls, v: str, info) -> str:
        """口令策略 + 新旧不同，**一个 validator 内串起来做**。

        ⚠️ 刻意不拆成两个 ``@field_validator("new_password")``：同字段多个 after-validator
        的执行顺序在 Pydantic 里不直观，而这两条检查有明确的先后语义（先判该口令本身
        是否可用，再判它是否与原口令相同）。写成一个函数，顺序自明。
        """
        validate_password_policy(v)  # 审计 P2-#10：长度上限 / 弱口令黑名单
        old = (info.data or {}).get("old_password")
        if old is not None and v == old:
            raise ValueError("新密码不能与原密码相同")
        return v
