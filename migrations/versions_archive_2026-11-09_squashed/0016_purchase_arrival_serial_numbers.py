"""0016 采购到货序列号（联动同步供货到货）

- 给 purchase_arrivals 加 serial_numbers（TEXT 可空），用于承载「供货到货联动生成采购到货」
  时从供货到货（supply_shipments.serial_numbers）同步过来的设备序列号，换行分隔，
  口径与供货到货完全一致。
- 历史手工采购到货该行留 NULL，零风险。
- 与 init_db 双路：init_db 走 create_all（model 已加列），迁移库走本文件。
"""
from alembic import op
import sqlalchemy as sa


revision = "a1b2c3d4e5f6"
down_revision = "f6a8b0c2d4e5"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "purchase_arrivals",
        sa.Column("serial_numbers", sa.Text(), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("purchase_arrivals", "serial_numbers")
