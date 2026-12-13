"""0086 收/付款分摊明细表（supply_collection_shares / purchase_payment_shares）

背景
----
收款（create_collection）/付款（create_payment）提交时按权重比例分摊到各设备
（apportion_with_cap 最大余数法 + 逐轮封顶），但份额算完即弃、只回写
supply_items.received_amount / purchase_items.paid_amount——数据库不记录
「单笔收付款给每台设备分了多少」，前端无任何查看入口（2026-10-18 用户要求
一步到位落库）。

分摊依赖随时间会变的量（权重=整笔 line_amount 或本期请款明细快照、cap=当时
未收额、最大余数舍入），历史数据**无法事后反推** ⇒ 本迁移只建表，历史收款
诚实标注「未记录分摊明细」，不反推、不编造。

本迁移做什么
-----------
新建两张对称的份额子表（列/索引/FK 与 ``app/models/finance.py`` 的
SupplyCollectionShare / PurchasePaymentShare 逐字对应，对象差分守卫会比对），
并补 ``updated_at`` 的 BEFORE UPDATE 触发器（与 0013/0084 同手法——create_all
不建触发器，迁移库必须在此补齐）。

设计要点：
- 份额与 received_amount/paid_amount 回写**同事务**写入（commit 前），
  提交失败整体回滚，份额与回写永不不一致；
- 收付款无编辑/删除端点（只增不改）⇒ 份额表无需回滚路径；
- FK 均 CASCADE：主表/明细删除时份额随之消失（与 supply_collections.supply_item_id
  既有删除语义一致）。

幂等性
-------
两表各自 inspector 预检，已存在即跳过（新建库已由 init_db create_all 建好），
可反复 upgrade。

与 `init_db` 的双真源
--------------------
新建库由 ``init_db`` 的 ``create_all`` 依 models 定义建表（含全部索引）；
本迁移只服务存量迁移库。触发器侧：``app/database.py::_AUDIT_UPDATED_AT_TABLES``
已加两表 ⇒ create_all 库同样拿到 ``trg_*_updated_at``。
一致性由 ``tests/api/test_alembic_migration.py``（对象差分）钉住。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d8e9f0a1b2c3"  # 0086
down_revision: Union[str, None] = "c1d2e3f4a5b7"  # 0085 签收单号模板 PS 行
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLES = {
    "supply_collection_shares": {
        "fk_col": "fk_supply_collection_shares_collection_id",
        "fk_item": "fk_supply_collection_shares_supply_item_id",
        "parent": "supply_collections",
        "item": "supply_items",
    },
    "purchase_payment_shares": {
        "fk_col": "fk_purchase_payment_shares_payment_id",
        "fk_item": "fk_purchase_payment_shares_purchase_item_id",
        "parent": "purchase_payments",
        "item": "purchase_items",
    },
}


def upgrade() -> None:
    conn = op.get_bind()
    insp = sa.inspect(conn)
    for table, spec in TABLES.items():
        if table in insp.get_table_names():
            continue  # 幂等：新建库已由 init_db 建好，存量库才走下面
        col_name = "collection_id" if table.startswith("supply") else "payment_id"
        item_col = "supply_item_id" if table.startswith("supply") else "purchase_item_id"
        op.create_table(
            table,
            sa.Column("id", sa.Integer(), nullable=False),
            sa.Column(col_name, sa.Integer(), nullable=False),
            sa.Column(item_col, sa.Integer(), nullable=False),
            sa.Column("share_amount", sa.NUMERIC(precision=14, scale=2, asdecimal=True), nullable=False),
            sa.Column("weight", sa.NUMERIC(precision=14, scale=2, asdecimal=True), nullable=True),
            sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
            sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
            sa.ForeignKeyConstraint([col_name], [f"{spec['parent']}.id"], name=spec["fk_col"], ondelete="CASCADE"),
            sa.ForeignKeyConstraint([item_col], [f"{spec['item']}.id"], name=spec["fk_item"], ondelete="CASCADE"),
            sa.PrimaryKeyConstraint("id"),
        )
        op.create_index(op.f(f"ix_{table}_{col_name}"), table, [col_name], unique=False)
        op.create_index(op.f(f"ix_{table}_{item_col}"), table, [item_col], unique=False)
        op.create_index(f"ix_{table}_{col_name}_id", table, [col_name, "id"], unique=False)
        # updated_at 的 BEFORE UPDATE 触发器（set_updated_at() 函数由 0013 创建，此处只建触发器）
        op.execute(
            f"CREATE TRIGGER trg_{table}_updated_at BEFORE UPDATE ON {table} "
            f"FOR EACH ROW EXECUTE FUNCTION set_updated_at()"
        )


def downgrade() -> None:
    for table, spec in reversed(list(TABLES.items())):
        col_name = "collection_id" if table.startswith("supply") else "payment_id"
        item_col = "supply_item_id" if table.startswith("supply") else "purchase_item_id"
        op.execute(f"DROP TRIGGER IF EXISTS trg_{table}_updated_at ON {table}")
        op.drop_index(f"ix_{table}_{col_name}_id", table_name=table)
        op.drop_index(op.f(f"ix_{table}_{item_col}"), table_name=table)
        op.drop_index(op.f(f"ix_{table}_{col_name}"), table_name=table)
        op.drop_table(table)
