"""0024 物资分类树形化（2026-09-01，用户拍板：单亲树 + 跨父同名）

分类主数据从「平铺四级」改为「树形四级」：
- categories 新增 parent_id 自引用 FK（NULL=顶级；ON DELETE RESTRICT：有子级禁删，
  与 API 层「禁止删除有子级的分类」守卫互为兜底）。
- 唯一约束由 (contract_id, level, name) 改为 (contract_id, parent_id, name)：
  同一父级下子名唯一；不同父级下可同名（用户拍板「允许跨父同名」）。
- 存量分类清空（用户拍板「清空掉」）：0023 回填的平铺数据（9 条/合同）无树形
  语义，保留只会成为孤儿平铺节点；明细 SupplyItem.cate1~cate4 是自由文本快照，
  不受影响，由用户在树形页从零重建。
- level 列保留（由父级推导 1~4），供查询过滤与前端展示。
"""
from alembic import op
import sqlalchemy as sa

revision = "b8a9c0d1e2f3"
down_revision = "a7b6c5d4e3f2"  # 0023 分类下沉合同级
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1) 加 parent_id 可空列 + 自引用 FK（RESTRICT：有子级禁止删除）
    op.add_column("categories", sa.Column("parent_id", sa.Integer(), nullable=True))
    op.create_foreign_key(
        "fk_categories_parent_id_categories",
        "categories",
        "categories",
        ["parent_id"],
        ["id"],
        ondelete="RESTRICT",
    )
    op.create_index("ix_categories_parent_id", "categories", ["parent_id"])

    # 2) 唯一约束换锚：(contract_id, level, name) → (contract_id, parent_id, name)
    op.drop_constraint("uq_cat_contract_level_name", "categories", type_="unique")
    op.create_unique_constraint(
        "uq_cat_contract_parent_name", "categories", ["contract_id", "parent_id", "name"]
    )

    # 3) 存量分类清空（用户 2026-09-01 拍板）。0023 回填的平铺数据无树语义；
    #    保留还会因换锚后的约束与新语义冲突（同父同名、level 推导均不适用）。
    #    明细 cate1~cate4 为自由文本快照，删除主数据不影响已绑定明细。
    op.execute(sa.text("DELETE FROM categories"))

    # 4) 复合索引 (parent_id, level)：树遍历 + 按级过滤常用
    op.create_index("ix_categories_parent_level", "categories", ["parent_id", "level"])


def downgrade() -> None:
    # 回滚到平铺（合同级）语义。树形数据无法无损转回平铺：
    # 先断链（parent_id 置 NULL）规避 RESTRICT，再按 (contract_id, level, name)
    # 去重（跨父同名会折叠为最早一条），重建旧唯一约束后删除 parent_id。
    op.drop_index("ix_categories_parent_level", table_name="categories")
    op.drop_index("ix_categories_parent_id", table_name="categories")
    op.execute(sa.text("UPDATE categories SET parent_id = NULL"))
    op.execute(
        sa.text(
            """
            DELETE FROM categories
            WHERE id NOT IN (SELECT MIN(id) FROM categories GROUP BY contract_id, level, name)
            """
        )
    )
    op.drop_constraint("uq_cat_contract_parent_name", "categories", type_="unique")
    op.create_unique_constraint(
        "uq_cat_contract_level_name", "categories", ["contract_id", "level", "name"]
    )
    op.drop_constraint("fk_categories_parent_id_categories", "categories", type_="foreignkey")
    op.drop_column("categories", "parent_id")
