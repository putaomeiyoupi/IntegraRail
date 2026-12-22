"""mcp_read_audit.tool 白名单扩到 WP6 工具（2026-12-22，PLAN WP6 · 设计 §6）。

`0042_mcp_read_audit_tool_wp5` 把 `ck_mcp_read_audit_tool` 扩到 5 个工具（合同 2 + 往来/物资 3）。
WP6 新增 5 个仓库/资产工具并登记进 `models.MCP_READ_AUDIT_TOOLS`（唯一真源）⇒ 重建约束，
否则新工具写审计行会被 CheckConstraint 拒绝。

重建后白名单（与 `MCP_READ_AUDIT_TOOLS` 一致，共 10 个）：
`contract_list` `contract_get` `party_search` `material_search` `material_get`
`warehouse_stock` `warehouse_doc_search` `warehouse_doc_get` `asset_search` `asset_get`。
（WP7 追加调试 2 个时再出一条重建约束的迁移到 12 个。）

无数据变更；`downgrade` 还原为 WP5 的 5 工具白名单（回退前需确认无仓库/资产工具审计行）。
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0043_mcp_read_audit_tool_wp6"
down_revision: Union[str, None] = "0042_mcp_read_audit_tool_wp5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TOOLS_WP6 = (
    "contract_list", "contract_get",
    "party_search", "material_search", "material_get",
    "warehouse_stock", "warehouse_doc_search", "warehouse_doc_get",
    "asset_search", "asset_get",
)
_TOOLS_WP5 = (
    "contract_list", "contract_get", "party_search", "material_search", "material_get",
)


def _sql(tools: tuple) -> str:
    return "tool in (" + ", ".join("'%s'" % t for t in tools) + ")"


def upgrade() -> None:
    op.drop_constraint("ck_mcp_read_audit_tool", "mcp_read_audit", type_="check")
    op.create_check_constraint("ck_mcp_read_audit_tool", "mcp_read_audit", _sql(_TOOLS_WP6))


def downgrade() -> None:
    op.drop_constraint("ck_mcp_read_audit_tool", "mcp_read_audit", type_="check")
    op.create_check_constraint("ck_mcp_read_audit_tool", "mcp_read_audit", _sql(_TOOLS_WP5))
