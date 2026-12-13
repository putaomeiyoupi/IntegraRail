"""0023 物资分类下沉为合同级（2026-09-01，用户拍板：严格 contract_id 隔离）

- categories 新增 contract_id（FK → supply_contracts.id, ON DELETE CASCADE）：
  分类主数据从「全局共享」改为「按供货合同隔离」，不同合同各自维护四级分类树。
- 唯一约束由 (level, name) 改为 (contract_id, level, name)。
- 存量回填（用户 2026-09-01 已确认）：把既有全局分类**复制**到每一个现有供货合同
  （各合同独立起步、数据一致）；新合同从空开始，Excel 导入时自动同步（见 supply.py）。
- 明细 SupplyItem.cate1~cate4 为自由文本快照，不受影响。
"""
from alembic import op
import sqlalchemy as sa

revision = "a7b6c5d4e3f2"
down_revision = "c9d8e7f6a5b4"  # 0022 rounding_adj
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1) 加可空列（先回填、后收紧 NOT NULL，避免对存量行报错）
    op.add_column("categories", sa.Column("contract_id", sa.Integer(), nullable=True))

    # 2) 先移除旧唯一约束 (level, name)：回填会为每个合同复制一份 (level, name)，
    #    不先删旧约束必然触发唯一键冲突（存量库实跑踩坑：测试库空表掩盖了此问题）。
    op.drop_constraint("uq_cat_level_name", "categories", type_="unique")

    # 3) 存量回填：把既有全局分类复制到每个现有供货合同（幂等：仅处理 contract_id IS NULL 的行）
    op.execute(
        sa.text(
            """
            INSERT INTO categories (created_at, updated_at, contract_id, level, name)
            SELECT c.created_at, c.updated_at, sc.id, c.level, c.name
            FROM categories c
            CROSS JOIN supply_contracts sc
            WHERE c.contract_id IS NULL
            """
        )
    )

    # 3b) 原全局行复制完成后已无归属，删除之（否则 SET NOT NULL 失败）。
    #     EXISTS 保护：一张供货合同都没有时绝不删分类（该场景下 SET NOT NULL
    #     会显式失败、提醒人工介入，而不是静默丢数据）。
    op.execute(
        sa.text(
            """
            DELETE FROM categories
            WHERE contract_id IS NULL
              AND EXISTS (SELECT 1 FROM supply_contracts)
            """
        )
    )

    # 4) 收紧 NOT NULL + 建新唯一约束 + FK + 索引
    op.alter_column("categories", "contract_id", nullable=False)
    op.create_unique_constraint(
        "uq_cat_contract_level_name", "categories", ["contract_id", "level", "name"]
    )
    op.create_foreign_key(
        "fk_categories_contract_supply_contracts",
        "categories",
        "supply_contracts",
        ["contract_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index("ix_categories_contract_id", "categories", ["contract_id"])


def downgrade() -> None:
    # 回滚：去掉合同维度。重复行清理——保留每个 (level, name) 最早的一条（即原全局行），
    # 恢复旧唯一约束后删除 contract_id 列。
    op.drop_index("ix_categories_contract_id", table_name="categories")
    op.drop_constraint("fk_categories_contract_supply_contracts", "categories", type_="foreignkey")
    op.drop_constraint("uq_cat_contract_level_name", "categories", type_="unique")
    op.execute(
        sa.text(
            """
            DELETE FROM categories
            WHERE contract_id IS NOT NULL
              AND id NOT IN (SELECT MIN(id) FROM categories GROUP BY level, name)
            """
        )
    )
    op.create_unique_constraint("uq_cat_level_name", "categories", ["level", "name"])
    op.drop_column("categories", "contract_id")
