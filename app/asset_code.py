# -*- coding: utf-8 -*-
"""实物编码规则（R-0291 P1）：格式、规范化与校验位的**唯一实现**。

格式
----
```
{物料编码}-{6位全局件号}-{校验位}
PMP-001-000137-C
```

| 段 | 规则 |
|---|---|
| 物料编码 | `0-9` / `A-Z` / `-`，限长 12；保存前经 `normalize_material_code()` |
| 件号 | 6 位全局序列（P2 由 `asset_code_seq` 分配，绝不回收） |
| 校验位 | 36 字符集，逐字符取索引求和取模 36 |

为什么不用 Code39 的 43 字符集
------------------------------
43 字符集含**空格**与 `-`：末尾空格会被表单/CSV/扫码枪/数据库 `TRIM` 静默吞掉（码少一位，
校验永远失败）；`-` 与分隔符同形，按 `-` 切分会多出一段。2026-12-02 定稿改为 36。

解析规则
--------
**固定取最后一个字符为校验位**，不按 `-` 切分（物料编码本身含 `-`）。
校验时**跳过分隔符**：36 字符集里没有 `-`，直接 `index` 会 `ValueError`。

⚠️ 本模块是前后端共用的**唯一真源**：前端要校验时必须取同一字符集常量，
禁止各自硬编码（否则一端算 C、一端算 R，扫码永远对不上）。
"""
from __future__ import annotations

import re
from typing import Optional

#: 校验字符集（36 个，无空格、无歧义、URL 安全）
CHECK_CHARSET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"

#: 物料编码白名单与长度
MATERIAL_CODE_RE = re.compile(r"^[0-9A-Z-]{1,12}$")

#: 件号位数
SEQ_WIDTH = 6

SEP = "-"


def normalize_material_code(code: Optional[str]) -> str:
    """统一大写、去空格、去首尾空白。

    只做**无争议**的归一化：不改写字符、不删短横线（短横线是合法字符，且是编码分隔符）。
    不合规的编码由调用方用 `MATERIAL_CODE_RE` 拒绝，而不是在这里静默替换 ——
    静默替换会让「我以为存的是 A、实际是 B」这种问题永远查不出来。
    """
    return (code or "").strip().replace(" ", "").upper()


def is_valid_material_code(code: str) -> bool:
    return bool(MATERIAL_CODE_RE.match(code or ""))


def asset_check(payload: str) -> str:
    """计算校验位。`payload` 可带分隔符，计算时跳过。"""
    chars = [c for c in normalize_material_code(payload) if c != SEP]
    if not chars:
        raise ValueError("空编码无法计算校验位")
    try:
        total = sum(CHECK_CHARSET.index(c) for c in chars)
    except ValueError as e:  # 字符不在字符集内
        raise ValueError(f"编码含非法字符：{e}") from e
    return CHECK_CHARSET[total % len(CHECK_CHARSET)]


def format_asset_code(material_code: str, seq: int) -> str:
    """拼装完整实物编码（不含校验位计算之外的格式判断）。"""
    mc = normalize_material_code(material_code)
    if not is_valid_material_code(mc):
        raise ValueError(f"物料编码不合规：{material_code!r}")
    if seq < 1 or seq >= 10 ** SEQ_WIDTH:
        raise ValueError(f"件号超出 {SEQ_WIDTH} 位范围：{seq}")
    body = f"{mc}{SEP}{seq:0{SEQ_WIDTH}d}"
    return f"{body}{SEP}{asset_check(body)}"


def verify_asset_code(code: str) -> bool:
    """校验完整编码。

    格式固定为 `...<分隔符><校验位>` ⇒ **倒数第二位必须是分隔符**，倒数第一位是校验位。
    不按 `-` 切分：物料编码本身含 `-`，切分位置不确定；而位置是确定的。
    """
    s = normalize_material_code(code)
    if len(s) < 9 or s[-2] != SEP:
        return False
    payload, check = s[:-2], s[-1]
    try:
        return asset_check(payload) == check
    except ValueError:
        return False


__all__ = [
    "CHECK_CHARSET",
    "MATERIAL_CODE_RE",
    "SEQ_WIDTH",
    "normalize_material_code",
    "is_valid_material_code",
    "asset_check",
    "format_asset_code",
    "verify_asset_code",
]
