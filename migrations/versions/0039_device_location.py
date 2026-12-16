"""调试设备 · 安装位置树绑定（2026-12-16 新增）

`devices.location_id` → `commissioning_locations(id)`（可空、`ON DELETE RESTRICT`、索引）。
- 非空时是安装位置的唯一真源：展示/打印按位置树实时全路径派生（改名跟随），
  `install_location` 文本保留给旧数据兜底；选定后由业务层把旧文本清空；
- 被设备引用的位置节点禁删：业务层 400 + 本 FK 双重保护；
- 无数据回填（历史 `install_location` 文本原样保留，不猜对应节点）。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "0039_device_location"
down_revision: Union[str, None] = "0038_commissioning_locations"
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
    op.execute(sa.text(
        "ALTER TABLE devices ADD COLUMN IF NOT EXISTS location_id INTEGER"
    ))
    _add_fk("devices", "fk_d_location", "location_id", "commissioning_locations", "RESTRICT")
    op.execute(sa.text(
        "CREATE INDEX IF NOT EXISTS ix_devices_location_id ON devices (location_id)"
    ))


def downgrade() -> None:
    op.execute(sa.text("DROP INDEX IF EXISTS ix_devices_location_id"))
    op.execute(sa.text(
        "ALTER TABLE devices DROP CONSTRAINT IF EXISTS fk_d_location"
    ))
    op.execute(sa.text("ALTER TABLE devices DROP COLUMN IF EXISTS location_id"))
