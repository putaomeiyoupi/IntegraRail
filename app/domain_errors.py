# -*- coding: utf-8 -*-
"""领域异常（R-0330）：service 层的错误**不依赖 Web 框架**。

为什么要有这一层：`warehouse_movement` / `warehouse_service` / `assembly_service` /
`asset_service` 原来直接 `from fastapi import HTTPException` —— 后果不是"不好看"，
而是这些模块**真的不能脱离 Web 复用**：
  - seed 脚本、离线批处理要跑它们，就得先造一个 HTTP 上下文（或者 catch 一个
    本该属于传输层的异常）；
  - 纯计算的测试被迫走 TestClient 而不是直接调函数；
  - 于是「薄壳 + 第二实现」的土壤就有了（R-0310 的双实现事故正是这么长出来的）。

现在：service 只抛 `DomainError`，由全局 handler 转成 HTTP 响应。
`status` 保留 HTTP 状态码语义（400/404/409），因为前端的错误分支是按它写的 ——
换一套错误码等于把前端重写一遍，收益为零。
"""
from __future__ import annotations

from typing import Optional


class DomainError(Exception):
    """业务规则违反。`status` 沿用 HTTP 语义（由全局 handler 翻译）。"""

    def __init__(self, message: str, status: int = 400, code: Optional[str] = None):
        self.message = message
        self.status = status
        self.code = code
        super().__init__(message)


class InvalidError(DomainError):
    """400：请求本身不成立（校验失败、状态不允许做这个动作）。"""

    def __init__(self, message: str, code: Optional[str] = None):
        super().__init__(message, 400, code)


class NotFoundError(DomainError):
    """404：目标对象不存在。"""

    def __init__(self, message: str, code: Optional[str] = None):
        super().__init__(message, 404, code)


class ConflictError(DomainError):
    """409：与既有事实冲突（并发占用、重复键）。"""

    def __init__(self, message: str, code: Optional[str] = None):
        super().__init__(message, 409, code)
