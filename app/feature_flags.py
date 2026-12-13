"""功能降级开关（叶子模块）：只读环境变量，**不 import 任何 app 内模块**。

为什么单独成文件（2026-12-06 分层修复）：
    开关判定同时被**基础设施层**（`app/lifespan.py` 的启动档位日志）和**路由层**
    （`app/routers/pur_contract.py` 的候选收窄）使用。判定函数原先放在
    `app/routers/purchase.py`，于是 lifespan 只能 `from .routers import purchase`
    —— 启动装配反向依赖 HTTP 层：改路由的 import 会连带影响启动，且架构诊断里
    表现为「app → app-routers」的跨层边。
    ⇒ 判定收敛到本叶子模块，两层都只依赖它，方向单一（谁都不反向依赖）。

约定（与既有 `supply.match_guard_enabled()` 一致）：
    `SSR_<FEATURE>`，取值 `"0"` 关闭、其余启用；**同一开关只允许一处完整读取**，
    禁止在调用点重新 `os.getenv()`（双源必然随时间漂移）。

⚠️ 本模块**只允许** import 标准库。一旦引入 app 内模块，叶子属性即失效，
   分层修复会回潮。
"""
from __future__ import annotations

import os


def cand_scope_enabled() -> bool:
    """「下单候选采购明细上下文校验」开关（降级用）。

    默认启用；设置环境变量 SSR_CAND_SCOPE=0 可关闭，退回「按 material_id 全库查询」的旧行为。
    命名与读取逻辑刻意对齐 supply.match_guard_enabled()（SSR_<FEATURE>，"0"=关闭），
    遵循本项目「新增校验必配降级开关、同一开关全项目单点读取」的既有约定。

    背景见 docs/system_design_followups.md §4.2：candidate-items 原先只做模块级功能权限
    校验、对 material_id 不做任何上下文约束，持 logistics:read（时名 logistics:write）的用户
    可以遍历 material_id 枚举出全库采购合同号 / 供应商名 / 计划量 / 未下单量等商业敏感信息。
    """
    return (os.getenv("SSR_CAND_SCOPE", "1") or "1").strip() != "0"
