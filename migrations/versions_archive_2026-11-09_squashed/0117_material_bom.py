"""套装（BOM）组成表 —— `material_boms`（2026-11-07）

设计见 `docs/system_design_kit_bom_2026-11-07.md` §3.1：

- 一行 = 「每 1 单位父件需要多少子件」，支持任意层树（递归展开）；
- 约束：父+子唯一、`qty_per > 0`、父子不能相同；
- 索引：`ix_mb_product (product_material_id) WHERE is_active`（递归按父件查子件）。

**全部语句幂等**（`IF NOT EXISTS` / `DO $$` 判存在）：`init_db` 的 `create_all` 会先建表，
alembic 再跑本迁移时不能报错；反之亦然。本迁移**只新增**，不改任何历史表。

⚠️ PK / FK / UNIQUE / CHECK / INDEX 的名字与 `app/models/warehouse.py::MaterialBom`
   逐字一致（对象差分守卫按名对账）。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c8d1e4f7b0a3"
down_revision: Union[str, None] = "a4c7f0b3d982"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(sa.text("""
        CREATE TABLE IF NOT EXISTS material_boms (
            id                    SERIAL PRIMARY KEY,
            product_material_id   INTEGER      NOT NULL,
            component_material_id INTEGER      NOT NULL,
            qty_per               NUMERIC(14,4) NOT NULL,
            is_active             BOOLEAN      NOT NULL DEFAULT true,
            remark                VARCHAR(255),
            created_at            TIMESTAMPTZ  NOT NULL DEFAULT now(),
            updated_at            TIMESTAMPTZ  NOT NULL DEFAULT now(),
            CONSTRAINT ck_mb_qty_positive CHECK (qty_per > 0),
            CONSTRAINT ck_mb_not_self     CHECK (product_material_id <> component_material_id)
        )
    """))
    # FK 分开加（表可能由 create_all 先建好，约束名必须与模型逐字一致）
    for name, col in (("fk_mb_product", "product_material_id"),
                      ("fk_mb_component", "component_material_id")):
        op.execute(sa.text(f"""
            DO $$
            BEGIN
                IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = '{name}') THEN
                    ALTER TABLE material_boms
                    ADD CONSTRAINT {name} FOREIGN KEY ({col})
                    REFERENCES materials(id) ON DELETE RESTRICT;
                END IF;
            END $$;
        """))
    op.execute(sa.text("""
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1 FROM pg_constraint WHERE conname = 'uq_mb_product_component'
            ) THEN
                ALTER TABLE material_boms
                ADD CONSTRAINT uq_mb_product_component
                UNIQUE (product_material_id, component_material_id);
            END IF;
        END $$;
    """))
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_mb_product ON material_boms (product_material_id) "
        "WHERE is_active"
    ))
    # 审计触发器：`init_db` 会给每张未排除的业务表挂 `trg_audit_change`（见 app/audit.py），
    # alembic 侧必须同步，否则「alembic vs init_db 12 类对象对账」会报触发器数量差一。
    op.execute(sa.text("DROP TRIGGER IF EXISTS trg_audit_change ON material_boms"))
    op.execute(sa.text(
        "CREATE TRIGGER trg_audit_change "
        "AFTER INSERT OR UPDATE OR DELETE ON material_boms "
        "FOR EACH ROW EXECUTE FUNCTION ssr_audit_change()"
    ))


def downgrade() -> None:
    op.execute(sa.text("DROP TRIGGER IF EXISTS trg_audit_change ON material_boms"))
    op.execute(sa.text("DROP INDEX IF EXISTS ix_mb_product"))
    op.execute(sa.text("DROP TABLE IF EXISTS material_boms"))
