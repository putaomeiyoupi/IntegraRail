"""客户/供应商虚拟仓回填（v4 批 2）

v4 §1.1：客户/供应商没有实体仓时，建一个**虚拟仓**用于统计，也是仓、参与入/出。
档案新建时由 `parties.create_customer/create_supplier` 自动创建；本迁移为**存量**补建。

幂等：`NOT EXISTS` 该所有者已有任意仓；编码/名称与自动创建逻辑一致。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "d1f4a7b2e539"
down_revision: Union[str, None] = "c9e3f6a1d428"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(sa.text("""
        INSERT INTO warehouses
            (code, name, warehouse_type, owner_type, owner_customer_id,
             is_virtual, is_default, is_active, sort_order, remark,
             created_at, updated_at)
        SELECT 'CUS-V' || c.id,
               left(c.name || '-虚拟仓', 120),
               'temp', 'customer', c.id,
               true, true, true, 0,
               '存量客户补建的虚拟仓（v4）',
               now(), now()
          FROM customers c
         WHERE NOT EXISTS (
                SELECT 1 FROM warehouses w WHERE w.owner_customer_id = c.id
         )
           AND NOT EXISTS (
                SELECT 1 FROM warehouses w WHERE w.code = 'CUS-V' || c.id
         )
    """))
    op.execute(sa.text("""
        INSERT INTO warehouses
            (code, name, warehouse_type, owner_type, owner_supplier_id,
             is_virtual, is_default, is_active, sort_order, remark,
             created_at, updated_at)
        SELECT 'SUP-V' || s.id,
               left(s.name || '-虚拟仓', 120),
               'temp', 'supplier', s.id,
               true, true, true, 0,
               '存量供应商补建的虚拟仓（v4）',
               now(), now()
          FROM suppliers s
         WHERE NOT EXISTS (
                SELECT 1 FROM warehouses w WHERE w.owner_supplier_id = s.id
         )
           AND NOT EXISTS (
                SELECT 1 FROM warehouses w WHERE w.code = 'SUP-V' || s.id
         )
    """))


def downgrade() -> None:
    # 只删除**本迁移特征**（虚拟仓 + 备注）的仓；用户建的不动
    op.execute(sa.text(
        "DELETE FROM warehouses WHERE is_virtual AND remark LIKE '存量%补建的虚拟仓（v4）'"
    ))
