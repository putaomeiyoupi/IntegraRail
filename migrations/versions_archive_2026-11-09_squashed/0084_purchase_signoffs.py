"""0084 采购签收表（purchase_signoffs）

背景
----
供货合同「移交记录」2026-10-17 更名「移交」并新增「附件」列；同日在采购合同补一个
对称功能——「签收」（供应商 -> 我方的收货确认，位置在「到货」页签右侧）。签收记录
镜像供货侧 ``transfer_records``：挂在采购到货单上（``arrival_id``），含从/到/数量/
日期/经手人/备注/序列号子集；单号由后端按 PS 模板自动分配（numbering_alloc 的
"PS" scope，与 "TR" 各自独立计数）。

本迁移做什么
-----------
新建 ``purchase_signoffs`` 表（列/索引/FK 与 ``app/models/logistics.py::PurchaseSignoff``
逐字对应，对象差分守卫会比对），并补 ``updated_at`` 的 BEFORE UPDATE 触发器
（与 0013 同手法——``create_all`` 不建触发器，迁移库必须在此补齐）。

幂等性
-------
表已存在即整体跳过（inspector 预检），可反复 upgrade。

与 `init_db` 的双真源
--------------------
新建库由 ``init_db`` 的 ``create_all`` 依 models 定义建表（含全部索引）；本迁移只
服务存量迁移库。触发器侧：``app/database.py::_AUDIT_UPDATED_AT_TABLES`` 已加
``purchase_signoffs`` ⇒ create_all 库同样拿到 ``trg_purchase_signoffs_updated_at``。
一致性由 ``tests/api/test_alembic_migration.py``（对象差分）钉住。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "f7a8b9c0d1e2"  # 0084
down_revision: Union[str, None] = "e6f7a8b9c0d1"  # 0083 明细调整审计扩展税率维度
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "purchase_signoffs"


def upgrade() -> None:
    conn = op.get_bind()
    insp = sa.inspect(conn)
    if TABLE in insp.get_table_names():
        return  # 幂等：新建库已由 init_db 建好，存量库才走下面
    op.create_table(
        TABLE,
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("signoff_no", sa.String(length=60), nullable=True),
        sa.Column("arrival_id", sa.Integer(), nullable=True),
        sa.Column("contract_id", sa.Integer(), nullable=False),
        sa.Column("from_party", sa.String(length=150), nullable=True),
        sa.Column("to_party", sa.String(length=150), nullable=True),
        sa.Column("qty", sa.NUMERIC(precision=14, scale=4, asdecimal=False), nullable=False),
        sa.Column("signoff_date", sa.Date(), nullable=False),
        sa.Column("handler", sa.String(length=100), nullable=True),
        sa.Column("remark", sa.Text(), nullable=True),
        sa.Column("serial_numbers", sa.Text(), nullable=True),
        sa.Column("created_by", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        # FK 不显式命名：与 models 侧（未写 name=）及既有同构表 transfer_records
        # （0001）逐字一致——PG 自动名 <表>_<列>_fkey 两条建库路径相同。
        sa.ForeignKeyConstraint(["contract_id"], ["purchase_contracts.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["arrival_id"], ["purchase_arrivals.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_purchase_signoffs_signoff_no"), TABLE, ["signoff_no"], unique=True)
    op.create_index(op.f("ix_purchase_signoffs_arrival_id"), TABLE, ["arrival_id"], unique=False)
    op.create_index(op.f("ix_purchase_signoffs_contract_id"), TABLE, ["contract_id"], unique=False)
    op.create_index(op.f("ix_purchase_signoffs_created_by"), TABLE, ["created_by"], unique=False)
    op.create_index("ix_purchase_signoffs_contract_id_id", TABLE, ["contract_id", "id"], unique=False)
    # updated_at 的 BEFORE UPDATE 触发器（set_updated_at() 函数由 0013 创建，此处只建触发器）
    op.execute(
        f"CREATE TRIGGER trg_{TABLE}_updated_at BEFORE UPDATE ON {TABLE} "
        f"FOR EACH ROW EXECUTE FUNCTION set_updated_at()"
    )


def downgrade() -> None:
    op.execute(f"DROP TRIGGER IF EXISTS trg_{TABLE}_updated_at ON {TABLE}")
    op.drop_index("ix_purchase_signoffs_contract_id_id", table_name=TABLE)
    op.drop_index(op.f("ix_purchase_signoffs_created_by"), table_name=TABLE)
    op.drop_index(op.f("ix_purchase_signoffs_contract_id"), table_name=TABLE)
    op.drop_index(op.f("ix_purchase_signoffs_arrival_id"), table_name=TABLE)
    op.drop_index(op.f("ix_purchase_signoffs_signoff_no"), table_name=TABLE)
    op.drop_table(TABLE)
