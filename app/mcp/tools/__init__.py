"""MCP 业务只读工具注册表（PLAN WP3）。

`BUSINESS_TOOLS` 是业务工具名 → 处理函数的唯一真源：
- `register_all(mcp)` 把全部业务工具注册进 MCPServer；
- `server.py::_kb_health` 的 `tools` 列表由本注册表 + `KB_TOOL_NAMES` 派生；
- `models.MCP_READ_AUDIT_TOOLS`（审计白名单）必须与 `BUSINESS_TOOLS` 名称集合一致
  （WP4 契约守卫断言）。
"""
from __future__ import annotations

from typing import Any, Callable, Iterable

from . import assets, commissioning, contracts, materials, parties, warehouse

#: 业务只读工具注册表（name → handler）。新增业务工具在此登记，并同步:
#:   ① models.MCP_READ_AUDIT_TOOLS；② `app/mcp/tools/` 对应域模块
BUSINESS_TOOLS: dict[str, Callable[..., Any]] = {
    "contract_list": contracts.contract_list,
    "contract_get": contracts.contract_get,
    "party_search": parties.party_search,
    "material_search": materials.material_search,
    "material_get": materials.material_get,
    "warehouse_stock": warehouse.warehouse_stock,
    "warehouse_doc_search": warehouse.warehouse_doc_search,
    "warehouse_doc_get": warehouse.warehouse_doc_get,
    "asset_search": assets.asset_search,
    "asset_get": assets.asset_get,
    "commissioning_device_search": commissioning.commissioning_device_search,
    "commissioning_device_get": commissioning.commissioning_device_get,
}


def tool_names() -> list[str]:
    """已注册业务工具名列表（保持注册顺序）。"""
    return list(BUSINESS_TOOLS)


def register_all(mcp) -> None:
    """把所有业务工具注册到 MCPServer（在 build_server 末尾调用）。"""
    for fn in BUSINESS_TOOLS.values():
        mcp.tool()(fn)
