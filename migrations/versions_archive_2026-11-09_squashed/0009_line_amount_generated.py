"""0009 line_amount 生成列（STORED generated column）

- supply_items / purchase_items 各加 `line_amount NUMERIC(30,2) GENERATED ALWAYS AS
  (round((coalesce(planned_qty,0) * coalesce(unit_price,0) * (1 + coalesce(tax_rate,0))), 2)) STORED`
- 取代原 Python 侧 hybrid_property / build 手算：DB 为单一真源，随上游三列自动同步
- 精度 NUMERIC(30,2)（整数 28 位）覆盖业务理论上限 MAX_QTY×MAX_AMOUNT×(1+MAX_TAX_RATE)≈1e24
- 表达式全 immutable（coalesce/round 均 immutable、只引用同表列），满足 PG 生成列约束
- 舍入模式说明：PG round() 为 ROUND_HALF_UP（四舍五入），与 Python round() 的
  ROUND_HALF_EVEN（银行家舍入）在 x.xx5 边界可能差 0.01；业务数据极少触发，可接受
"""
from alembic import op
import sqlalchemy as sa

revision = "9b4c7d2e8f1a"
down_revision = "8a2f4b6c9d1e"

_LINE_AMOUNT_EXPR = (
    "round((coalesce(planned_qty,0) * coalesce(unit_price,0) * (1 + coalesce(tax_rate,0))), 2)"
)


def upgrade() -> None:
    for tbl in ("supply_items", "purchase_items"):
        op.add_column(
            tbl,
            sa.Column(
                "line_amount",
                sa.Numeric(30, 2),
                sa.Computed(_LINE_AMOUNT_EXPR, persisted=True),
                nullable=False,
            ),
        )


def downgrade() -> None:
    op.drop_column("supply_items", "line_amount")
    op.drop_column("purchase_items", "line_amount")
