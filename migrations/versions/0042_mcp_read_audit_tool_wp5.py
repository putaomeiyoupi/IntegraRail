"""mcp_read_audit.tool 白名单扩到 WP5 工具（2026-12-22，PLAN WP5 · 设计 §6）。

`0041_mcp_read_audit` 建表时 CheckConstraint `ck_mcp_read_audit_tool` 只含
`contract_list` / `contract_get`（当时 P0 工具集）。WP5 新增 3 个业务只读工具
并登记进 `models.MCP_READ_AUDIT_TOOLS`（唯一真源）⇒ 必须重建约束，否则新工具
写审计行会被 CheckConstraint 拒绝（`CheckViolation`）。

重建后白名单（与 `MCP_READ_AUDIT_TOOLS` 一致）：
`contract_list` / `contract_get` / `party_search` / `material_search` / `material_get`。
（WP6 追加仓库/资产 5 个、WP7 追加调试 2 个时同样各出一条重建约束的迁移。）

无数据变更；`downgrade` 还原为 0041 的 2 工具白名单（回退前需确认无新增工具审计行）。
"""
from typing import Sequence, Union

from alembic import op

revision: str = "0042_mcp_read_audit_tool_wp5"
down_revision: Union[str, None] = "0041_mcp_read_audit"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TOOLS_WP5 = (
    "contract_list", "contract_get", "party_search", "material_search", "material_get",
)
_TOOLS_P0 = ("contract_list", "contract_get")


def _sql(tools: tuple) -> str:
    return "tool in (" + ", ".join("'%s'" % t for t in tools) + ")"


def upgrade() -> None:
    op.drop_constraint("ck_mcp_read_audit_tool", "mcp_read_audit", type_="check")
    op.create_check_constraint("ck_mcp_read_audit_tool", "mcp_read_audit", _sql(_TOOLS_WP5))


def downgrade() -> None:
    op.drop_constraint("ck_mcp_read_audit_tool", "mcp_read_audit", type_="check")
    op.create_check_constraint("ck_mcp_read_audit_tool", "mcp_read_audit", _sql(_TOOLS_P0))
