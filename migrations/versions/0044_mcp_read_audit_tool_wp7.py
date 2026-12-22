"""mcp_read_audit.tool 白名单扩到 WP7 工具（2026-12-22，PLAN WP7 · 设计 §6）。

`0043_mcp_read_audit_tool_wp6` 把 `ck_mcp_read_audit_tool` 扩到 10 个工具（合同 2 + 往来/物资 3
+ 仓库/资产 5）。WP7 新增 2 个调试工具并登记进 `models.MCP_READ_AUDIT_TOOLS`（唯一真源）⇒
重建约束为**全部 12 个业务工具**（与 PLAN WP8「注册齐 12 个」一致）。

重建后白名单：
`contract_list` `contract_get` `party_search` `material_search` `material_get`
`warehouse_stock` `warehouse_doc_search` `warehouse_doc_get` `asset_search` `asset_get`
`commissioning_device_search` `commissioning_device_get`。

无数据变更；`downgrade` 还原为 WP6 的 10 工具白名单（回退前需确认无调试工具审计行）。
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0044_mcp_read_audit_tool_wp7"
down_revision: Union[str, None] = "0043_mcp_read_audit_tool_wp6"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TOOLS_WP7 = (
    "contract_list", "contract_get",
    "party_search", "material_search", "material_get",
    "warehouse_stock", "warehouse_doc_search", "warehouse_doc_get",
    "asset_search", "asset_get",
    "commissioning_device_search", "commissioning_device_get",
)
_TOOLS_WP6 = (
    "contract_list", "contract_get",
    "party_search", "material_search", "material_get",
    "warehouse_stock", "warehouse_doc_search", "warehouse_doc_get",
    "asset_search", "asset_get",
)


def _sql(tools: tuple) -> str:
    return "tool in (" + ", ".join("'%s'" % t for t in tools) + ")"


def upgrade() -> None:
    op.drop_constraint("ck_mcp_read_audit_tool", "mcp_read_audit", type_="check")
    op.create_check_constraint("ck_mcp_read_audit_tool", "mcp_read_audit", _sql(_TOOLS_WP7))


def downgrade() -> None:
    op.drop_constraint("ck_mcp_read_audit_tool", "mcp_read_audit", type_="check")
    op.create_check_constraint("ck_mcp_read_audit_tool", "mcp_read_audit", _sql(_TOOLS_WP6))
