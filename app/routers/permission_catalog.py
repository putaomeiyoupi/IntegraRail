# -*- coding: utf-8 -*-
"""权限字典只读端点（/permissions、/permissions/modules、/permissions/bundles）。

独立成模块的原因：auth_users.py 已接近单文件 800 行门禁上限（C16），权限目录/模块口径/模块包
都是**纯常量派生**、只依赖登录，拆到这里避免继续膨胀账号与用户管理路由。
"""
from typing import Dict, List

from fastapi import APIRouter, Depends

from ..deps import get_current_user
from ..permissions import (
    MODULE_BUNDLES,
    MODULE_SCOPE,
    PERMISSION_CATALOG,
    SENSITIVE_CODES,
    SYSTEM_CODES,
)
from .. import schemas

permission_router = APIRouter(tags=["用户管理"])


@permission_router.get(
    "/permissions",
    response_model=List[schemas.PermissionCatalogItem],
    summary="权限码字典（前端勾选矩阵数据源）",
    dependencies=[Depends(get_current_user)],
)
async def list_permission_catalog():
    """返回全部可用权限码（code / 中文标签 / 分组），纯常量不查库。

    顺序 = ``permissions._CATALOG`` 的声明顺序（业务模块顺序，非字典序），
    前端可直接按 group 分段渲染。**前端禁止硬编码权限码，一律从此接口拉取。**
    """
    return PERMISSION_CATALOG


@permission_router.get(
    "/permissions/modules",
    response_model=Dict[str, Dict[str, List[str]]],
    summary="模块访问码 → 该模块的实际闸门与所属分组（用户管理页准入表的数据源）",
    dependencies=[Depends(get_current_user)],
)
async def list_module_scope():
    """返回 ``{module 码: {"gates": [...], "groups": [...]}}``，纯常量不查库。

    ⚠️ 为什么要下发而不是让前端写死：``module:*`` 在后端**零校验**（只是导航开关），
    「给了入口、没给读权限」是能配出来的组合 —— 前端要靠它**如实展示**该模块
    「缺了哪个码就会是空页面」，并双向提醒。真源是各端点上的 ``require_permission(...)``，
    本表是它的派生镜像（见 ``app/permissions.py::MODULE_SCOPE``）。
    """
    return {m: {"gates": list(v["gates"]), "groups": list(v["groups"])}
            for m, v in MODULE_SCOPE.items()}


@permission_router.get(
    "/permissions/bundles",
    summary="分层混合模块包（三态包 / 敏感码 / 系统码；只读派生镜像）",
    dependencies=[Depends(get_current_user)],
)
async def list_permission_bundles():
    """返回模块三态包 + 系统管理码（纯常量不查库；代码真源 = app/permissions.py）。

    - ``modules[module] = {read, operate, sensitive}``（不含 ``module:*`` 准入码）；
    - ``system``：不属于任何模块的系统管理码（独立显式勾选）；
    - ``sensitive``：全部敏感码（模块级 + 系统级），便于前端/文档展示。
    """
    return {
        "modules": {
            mod: {
                "read": list(spec["read"]),
                "operate": list(spec["operate"]),
                "sensitive": list(spec["sensitive"]),
            }
            for mod, spec in MODULE_BUNDLES.items()
        },
        "system": list(SYSTEM_CODES),
        "sensitive": sorted(SENSITIVE_CODES),
    }
