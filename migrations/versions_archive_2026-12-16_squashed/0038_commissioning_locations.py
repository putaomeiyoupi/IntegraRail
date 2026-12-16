"""调试管理 · 位置树（2026-12-16 新增）

新增表 `commissioning_locations` —— 挂在项目根下的第三棵树（每项目一棵、任意深度）。
方案要点（2026-12-16 使用者拍板）：
- `project_id` → `project_nodes.id`（**项目根**，业务层强制 `parent_id IS NULL`），RESTRICT；
- `parent_id` 自引用（NULL = 该位置树顶级），RESTRICT；
- `UNIQUE(project_id, parent_id, name)`（`uq_cl_triple`）；顶级重名由业务层查重
  （PG 的 NULL 不参与唯一比较 —— 同 `commissioning_categories`）；
- 可选项：`code`（位置编码）/ `node_type`（自由文本类型）/ `sort_order` / `is_active`；
- 一期**不绑定设备/模板**、不参与冻结/滞留；无数据回填；
- 新表必须挂 `trg_audit_change`（漏了静默无审计，守卫用例判红）。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0038_commissioning_locations"
down_revision: Union[str, None] = "0037_retire_sellable_qty"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _add_fk(table: str, name: str, column: str, target: str, ondelete: str | None = None) -> None:
    """幂等加外键（`ALTER TABLE ADD CONSTRAINT` 不支持 IF NOT EXISTS，故查 pg_constraint）。"""
    suffix = f" ON DELETE {ondelete}" if ondelete else ""
    op.execute(sa.text(f"""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = '{name}') THEN
                ALTER TABLE {table} ADD CONSTRAINT {name} FOREIGN KEY ({column})
                    REFERENCES {target} (id){suffix};
            END IF;
        END $$;
    """))


def upgrade() -> None:
    op.execute(sa.text("""
        CREATE TABLE IF NOT EXISTS commissioning_locations (
            id          SERIAL       NOT NULL,
            project_id  INTEGER      NOT NULL,
            parent_id   INTEGER,
            name        VARCHAR(200) NOT NULL,
            code        VARCHAR(50),
            node_type   VARCHAR(50),
            sort_order  INTEGER      NOT NULL DEFAULT 0,
            is_active   BOOLEAN      NOT NULL DEFAULT true,
            remark      TEXT,
            created_by  INTEGER,
            created_at  TIMESTAMPTZ  NOT NULL DEFAULT now(),
            CONSTRAINT commissioning_locations_pkey PRIMARY KEY (id)
        )
    """))
    _add_fk("commissioning_locations", "fk_cl_project",
            "project_id", "project_nodes", "RESTRICT")
    _add_fk("commissioning_locations", "fk_cl_parent",
            "parent_id", "commissioning_locations", "RESTRICT")
    _add_fk("commissioning_locations", "fk_cl_created_by",
            "created_by", "users")
    # 唯一约束（模型侧是 UniqueConstraint，迁移侧也必须是 CONSTRAINT；写成 unique index
    # 会与 `alembic check` 的对象差分对不上）
    op.execute(sa.text("""
        DO $$
        BEGIN
            IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'uq_cl_triple') THEN
                ALTER TABLE commissioning_locations
                    ADD CONSTRAINT uq_cl_triple UNIQUE (project_id, parent_id, name);
            END IF;
        END $$;
    """))
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_commissioning_locations_name "
        "ON commissioning_locations (name)"
    ))
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_commissioning_locations_parent_id "
        "ON commissioning_locations (parent_id)"
    ))
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_commissioning_locations_project_id "
        "ON commissioning_locations (project_id)"
    ))
    # 审计触发器（新业务表必须挂；漏了是静默无审计）
    op.execute(sa.text("DROP TRIGGER IF EXISTS trg_audit_change ON commissioning_locations"))
    op.execute(sa.text(
        "CREATE TRIGGER trg_audit_change AFTER INSERT OR UPDATE OR DELETE "
        "ON commissioning_locations FOR EACH ROW EXECUTE FUNCTION ssr_audit_change()"
    ))


def downgrade() -> None:
    op.execute(sa.text("DROP TRIGGER IF EXISTS trg_audit_change ON commissioning_locations"))
    op.execute(sa.text("DROP TABLE IF EXISTS commissioning_locations"))
