"""配置里敏感字段的对称加密（Fernet）—— 唯一用途：冷库连接密码。

背景（2026-10-30，`R-0240` 追加）：用户要求「冷库地址的设置也放在 UI 里」，独立实例
必须能填**用户名/密码** ⇒ 密码要有落库形态。明文落库不可接受（`audit_archive_config`
整行会被审计快照进 `change_log`，那等于把密码写进两份表），故加密存储。

密钥派生
--------
`SHA-256(<种子> + ":audit-archive")` → urlsafe_b64 → Fernet key。
种子 = `resolved_audit_secret()`：**`AUDIT_SECRET_KEY` 优先，留空回落 `JWT_SECRET`**。

为什么要能独立（2026-10-30 用户定调）：只用 `JWT_SECRET` 时，**每次轮换 JWT 都会让
已存密码解不开**（用户要去 UI 重填、自动归档静默停摆）。设了 `AUDIT_SECRET_KEY` 后，
轮换 JWT 不影响冷库密码。

⚠️ 默认（未设 `AUDIT_SECRET_KEY`）仍依赖 `JWT_SECRET` 稳定：
   · 生产：`JWT_SECRET` 由环境变量固定 ⇒ 解密稳定；
   · development 且未设 `JWT_SECRET`：启动期生成**进程内随机**密钥
     （`lifespan.py`）⇒ **重启后旧密文解不开**。
   以上所有解不开的情况都**不会崩**：`decrypt_secret` 返回 `None`，UI 显示
   「密文已失效，请重新输入」，归档时报可读错误。语义 = 换身份就得重填凭据。

⚠️ `AUDIT_SECRET_KEY` 一旦启用过审计分库即应视为**长期稳定值**：改它等价于作废已存密码。
   初次设置请取**当前 `JWT_SECRET` 的值**，这样已有密文继续可解（零重填）。

⚠️ 不要在别处再写一份 key 派生 —— 加解密必须走本模块两个函数，否则一处改盐、
   另一处没改 ⇒ 密码"时好时坏"。
"""
from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken

from .config import resolved_audit_secret

#: 派生盐（与打印二维码的 ":print-qr" 同风格；改它等于作废所有已存密文）
_SALT = b":audit-archive"


def _fernet() -> Fernet:
    # ⚠️ 每次调用都现取（不缓存）：配置热改 / 测试 monkeypatch 都能立即生效，
    #    也避免"模块导入时锁死一个旧密钥"这类难查的问题。
    seed = resolved_audit_secret().encode("utf-8")
    key = base64.urlsafe_b64encode(hashlib.sha256(seed + _SALT).digest())
    return Fernet(key)


def encrypt_secret(plain: str) -> str:
    """加密一个敏感字符串（空串返回空串，调用方按「未设置」处理）。"""
    plain = plain or ""
    if not plain:
        return ""
    return _fernet().encrypt(plain.encode("utf-8")).decode("ascii")


def decrypt_secret(token: str | None) -> str | None:
    """解密；**解不开返回 None**（密钥变更/密文损坏），绝不抛给调用方。

    返回 None 与「空密码」是不同的语义：None = 已配置但当前密钥解不开（需重填），
    空串 = 从未配置。
    """
    if not token:
        return None
    try:
        return _fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError, UnicodeError):
        return None
    except Exception:  # noqa: BLE001 - 任何异常都按「解不开」处理，不让配置页 500
        return None
