"""0014 物资模糊检索 pg_trgm（第2轮-5）

- CREATE EXTENSION pg_trgm（PG 13+ 为 trusted extension，库 owner 可建）。
- materials 建 GIN trgm 索引 ix_materials_trgm(name, spec, brand gin_trgm_ops)，
  加速 list_materials?q= 的 %kw% ilike。
- models.Material.__table_args__ 已声明同款索引；init_db 启动期幂等建（与迁移一致）。
"""
from alembic import op

revision = "e5f7a9b1c3d4"
down_revision = "d4e6f8a0b2c3"

_TRGM_INDEX_SQL = (
    "CREATE INDEX IF NOT EXISTS ix_materials_trgm ON materials "
    "USING gin (name gin_trgm_ops, spec gin_trgm_ops, brand gin_trgm_ops)"
)


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.execute(_TRGM_INDEX_SQL)


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS ix_materials_trgm")
    # 不 DROP EXTENSION：可能被其它对象/未来对象使用，且无业务影响。
