"""密码哈希与 JWT 令牌工具（直接使用 bcrypt，避免 passlib 与 bcrypt4 的兼容问题）。"""
from datetime import datetime, timedelta, timezone
import re

import bcrypt
import jwt
from .config import settings

# P1-3（docs/review_perf_login_2026-09-09.md）：rounds 12 → 11，单次校验 ~193ms → ~97ms
# （-50%），11 轮仍属可接受强度（OWASP 2023 起即建议 10 轮为下限）。评审验收阈值
# `/auth/login 热态 < 120ms` 依赖本项。存量 12 轮哈希经「登录成功透明重哈希」
# （auth_users.login → password_needs_rehash）逐步收敛，无需批量迁移脚本。
BCRYPT_ROUNDS = 11

# bcrypt 哈希成本段解析：$2b$12$<22位盐><31位摘要> 的第 2 段即 cost。
_BCRYPT_COST_RE = re.compile(r"^\$2[abxy]?\$(\d{2})\$")

# ------------------------- 口令策略（审计 P2-#10，2026-09-11） -------------------------
# bcrypt 只处理前 72 字节，超出部分**静默丢弃** —— 于是「1 个 200 字节的口令」与
# 「它的前 72 字节」等价，用户以为自己设了长口令，实际强度只有 72 字节。
# 策略改为**显式拒绝**而不是继续静默截断（拒绝 > 悄悄降级）。
MAX_PASSWORD_BYTES = 72

# 弱口令黑名单（精确匹配、大小写不敏感）。判据：公开泄露字典与安全基线里最常见的那些，
# 也就是自动化撞库脚本第一轮会试的集合。
#
# ⚠️ 维护纪律（改这个集合前必读）：
#   1. 本名单**只作用于「设置口令」**（建号 / 重置 / 改密），**绝不作用于登录** ——
#      否则存量用户会被自己的旧口令锁在门外，登录只校验哈希。
#   2. 新增条目必须**程序化核对**全仓测试与 seed 用到的口令字面量，零冲突才可入册：
#      `admin123` 之类既是默认口令、又被大量用例当作**登录**口令使用，入册不影响登录，
#      但任何被测试用于「设置」路径的口令（如 `qa123456` / `test1234` / `pw123456` /
#      `mynewpwd1` / `d17pass1` / `brandnew123` / `passw0rd123` / `mcp-pass-1` 等）
#      **一律不得入册**，否则会凭空制造一片红。
#   3. `admin123` 刻意**在册**：它就是本项目的出厂默认口令，不允许用户把口令改回默认值，
#      这是本次加固最有价值的一条。既有账号不受影响（登录不校验策略）。
_WEAK_PASSWORDS = frozenset({
    # 连号 / 重复
    "1234", "12345", "123456", "12345678", "123456789", "1234567890",
    "111111", "000000", "123123", "112233", "654321", "987654321",
    "666666", "888888", "88888888", "5201314", "aaaaaa", "abc123", "abcd1234",
    # 键盘序
    "qwerty", "qwerty123", "qwertyuiop", "asdfgh", "asdfghjkl", "zxcvbn", "zxcvbnm",
    "1qaz2wsx", "1q2w3e4r", "qazwsx", "qwe123", "qweasd", "zaq12wsx", "a123456",
    # 通用弱词
    "password", "password1", "password123", "passw0rd", "p@ssw0rd",
    "letmein", "welcome", "welcome1", "changeme", "secret", "default",
    "monkey", "dragon", "master", "shadow", "superman", "batman",
    "iloveyou", "sunshine", "princess", "football", "baseball",
    "guest", "user", "test", "test123",
    # 系统 / 中间件默认值（撞库脚本的常客）
    "admin", "admin123", "admin888", "adminadmin", "administrator",
    "root", "root123", "toor", "system", "oracle", "postgres", "mysql",
    "redis", "docker", "ansible",
})


def validate_password_policy(password: str) -> None:
    """口令策略校验：显式长度上限 + 弱口令黑名单。不合规抛 ``ValueError``（中文说明）。

    供 ``app/schemas/`` 的 ``field_validator`` 调用（Pydantic 会把 ValueError 转成
    422 并把 message 原样带给前端 —— 前端 ``http.js`` 已按 ``detail[].msg`` 拼接展示）。

    ⚠️ 刻意**不**做「必须含大小写数字符号」这类复杂度规则：它与 NIST SP 800-63B 的
    现行建议相悖（复杂度要求会促使用户写 ``Passw0rd!1`` 这类可预测变体，实际熵更低，
    却显著提高记忆成本与找回率）。真正有效的是「够长 + 不在泄露字典里」，即本函数这两条。

    Args:
        password: 待设置的口令明文。

    Raises:
        ValueError: 超过 ``MAX_PASSWORD_BYTES`` 字节，或命中弱口令黑名单 / 全同字符。
    """
    n_bytes = len(password.encode("utf-8"))
    if n_bytes > MAX_PASSWORD_BYTES:
        raise ValueError(
            f"密码过长：UTF-8 编码后 {n_bytes} 字节，上限 {MAX_PASSWORD_BYTES} 字节"
            f"（中文等非 ASCII 字符按 3 字节计）。"
            f"bcrypt 只使用前 {MAX_PASSWORD_BYTES} 字节，超出部分不会增加任何强度，"
            f"因此这里直接拒绝而不是悄悄截断 —— 请缩短后再提交。"
        )
    low = password.strip().lower()
    if low in _WEAK_PASSWORDS:
        raise ValueError(
            "密码过于简单，属于常见弱口令（易被撞库）。请换一个更长、"
            "且不包含常见单词或连号的密码。"
        )
    if len(set(password)) == 1:
        raise ValueError("密码不能是同一个字符的重复（如 aaaaaaaa），请更换。")


def _encode(password: str) -> bytes:
    """口令 → bcrypt 入参字节。

    ``pw[:72]`` 是 bcrypt 的算法上限（超出部分被算法静默丢弃）。**保留截断**是必须的：
    存量库里可能存着「设置时未受限」的长口令哈希，去掉截断会让这些账号直接登不进来
    （同一口令算出的哈希对不上）。新口令不再依赖这条路径 —— 已由
    :func:`validate_password_policy` 的 72 字节上限在入口拦下。
    """
    pw = password.encode("utf-8")
    return pw[:72]


def hash_password(password: str) -> str:
    return bcrypt.hashpw(_encode(password), bcrypt.gensalt(rounds=BCRYPT_ROUNDS)).decode("utf-8")


def password_needs_rehash(hashed: str) -> bool:
    """存量哈希是否需要重哈希到当前 ``BCRYPT_ROUNDS``（P1-3 登录透明升级用）。

    成本 ≠ 当前目标轮数（含存量 12 轮降级、解析失败的异常格式规整）都视为需要；
    登录成功后才触发（验证已通过，明文在手），禁用账号不升级（login 流程已前置拦截）。
    """
    m = _BCRYPT_COST_RE.match(hashed or "")
    if not m:
        return True
    return int(m.group(1)) != BCRYPT_ROUNDS


def verify_password(plain: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(_encode(plain), hashed.encode("utf-8"))
    except (ValueError, TypeError):
        return False


def create_access_token(
    subject: str | int,
    token_version: int = 0,
    expires_minutes: int | None = None,
) -> str:
    """签发访问令牌。

    Args:
        subject: 用户 id，写入 payload 的 ``sub``。
        token_version: 该用户当前的 ``users.token_version``，写入 payload 的 ``ver``。
            鉴权时由 ``deps.get_current_user`` 与库内值比对，不一致即判定凭证已失效
            （改密 / 管理员重置密码会把库内值 +1，从而一次性踢掉全部旧会话）。
            默认 0：与新建用户、以及升级前存量用户的库内默认值一致。
        expires_minutes: 有效期（分钟），默认取 ``settings.access_token_expire_minutes``。

    Returns:
        编码后的 JWT 字符串。
    """
    expire = datetime.now(timezone.utc) + timedelta(
        minutes=expires_minutes or settings.access_token_expire_minutes
    )
    payload = {"sub": str(subject), "ver": int(token_version or 0), "exp": expire}
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def create_media_token(
    subject: str | int,
    token_version: int = 0,
    expires_minutes: int | None = None,
) -> str:
    """签发媒体专用令牌（方案 B：?token= 传参安全收口）。

    与主令牌的区别仅在 payload 的 ``scope="media"`` 与更短的有效期：
      - 仅可访问媒体端点（/uploads、/api/qr/*，经 ``deps.get_user_bearer_or_query``）；
      - 拿去调用任何业务 API 会被 ``deps.get_current_user`` 以 403 拒绝；
      - ``sub`` / ``ver`` 与主令牌一致 → 改密 / 重置密码后同样立即失效（token_version 联动）。

    前端 ``<img>/<a>`` 标签无法携带 Authorization 头，URL 参数里放这枚短时效低价值
    令牌，替代此前直接进 URL 的 8 小时全权限主令牌。
    """
    expire = datetime.now(timezone.utc) + timedelta(
        minutes=expires_minutes or settings.media_token_expire_minutes
    )
    payload = {
        "sub": str(subject),
        "ver": int(token_version or 0),
        "exp": expire,
        "scope": "media",
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


#: MCP 只读服务令牌的合法 scope 集合（单一真源：签发校验 / MCP 鉴权 / deps 拒绝名单共用）。
#: - ``mcp_kb:read``：仅资料库 kb_* 工具（既有令牌与默认签发值，**不变**）；
#: - ``mcp:read``：资料库 + 业务域只读工具（须显式签发，不静默扩权）。
MCP_TOKEN_SCOPES: tuple[str, ...] = ("mcp_kb:read", "mcp:read")
MCP_TOKEN_DEFAULT_SCOPE = "mcp_kb:read"


def create_mcp_token(
    subject: str | int,
    mcp_token_version: int = 0,
    expires_days: int | None = None,
    scope: str = MCP_TOKEN_DEFAULT_SCOPE,
) -> str:
    """签发 MCP 只读服务令牌（D-20：外部 Agent 调用 MCP server）。

    与主令牌/媒体令牌三族并存的第三种 scope（取值见 ``MCP_TOKEN_SCOPES``）：
      - ``scope="mcp_kb:read"``（默认）：仅可调 `kb_*` 资料库工具；
      - ``scope="mcp:read"``（须显式传入）：可调 `kb_*` + 业务域只读工具；
      - 两族 scope 都只被 MCP server（app/mcp/auth.py）接受，指向真实账号；主/媒体令牌
        鉴权依赖均拒绝（``get_current_user`` 显式分支 403；``get_user_bearer_or_query``
        白名单 ``not in (None, "media")`` 即 401），令牌不可跨用。
        回归守卫 tests/api/test_mcp_media_channel.py + test_mcp_scope_matrix.py；
      - ``sub`` / ``ver`` 用 **users.mcp_token_version**（迁移 0036，独立版本号）——
        签发/重置 MCP 只 +1 该列，不影响主/媒体令牌（不误踢登录会话）；
        改密/重置密码时该列与 token_version 同时 +1（安全联动，旧 MCP 令牌作废）。

    有效期以天计（默认 ``settings.mcp_token_expire_days``）。JWT 的 exp 签发即锁定、
    无法事后延长——「续期」= 重置令牌（mcp_token_version+1 全废后重签），
    见 docs/mcp_kb_design.md §4.1.1。
    """
    if scope not in MCP_TOKEN_SCOPES:
        raise ValueError(f"非法 MCP 令牌 scope：{scope!r}（只允许 {MCP_TOKEN_SCOPES}）")
    expire = datetime.now(timezone.utc) + timedelta(
        days=expires_days or settings.mcp_token_expire_days
    )
    payload = {
        "sub": str(subject),
        "ver": int(mcp_token_version or 0),
        "exp": expire,
        "scope": scope,
    }
    return jwt.encode(payload, settings.jwt_secret, algorithm=settings.jwt_algorithm)


def decode_access_token(token: str) -> dict:
    return jwt.decode(token, settings.jwt_secret, algorithms=[settings.jwt_algorithm])
