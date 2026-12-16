"""疑似重复核实表（R-0328 / 方案 v2.1 §7.4）

quantity 物料的「到货 vs 手工入库重复加库存」（D2）在方案里是**明确接受**的：
不设入口拦截（会逼现场造假绕开），改为**事后可查 + 人工核实**。

这张表就是「事后可查」的落点：每一对候选（一 auto 一 manual）核实一次，
结论三选一 —— 确认重复（开反向单冲减）/ 确认是两批（verified_ok）/ 暂不处理。
"""
from alembic import op
import sqlalchemy as sa

revision = "0021_stock_overlap_reviews"
down_revision = "0020_assembly_labor_cost"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(sa.text("""
        CREATE TABLE IF NOT EXISTS stock_overlap_reviews (
            id              SERIAL       NOT NULL,
            move_id_auto    INTEGER      NOT NULL,
            move_id_manual  INTEGER      NOT NULL,
            status          VARCHAR(20)  NOT NULL DEFAULT 'pending',
            note            VARCHAR(300),
            reviewed_by     INTEGER,
            reviewed_at     TIMESTAMPTZ,
            created_at      TIMESTAMPTZ  NOT NULL DEFAULT now(),
            CONSTRAINT stock_overlap_reviews_pkey PRIMARY KEY (id),
            CONSTRAINT fk_sor_auto FOREIGN KEY (move_id_auto)
                REFERENCES stock_moves (id) ON DELETE CASCADE,
            CONSTRAINT fk_sor_manual FOREIGN KEY (move_id_manual)
                REFERENCES stock_moves (id) ON DELETE CASCADE,
            CONSTRAINT fk_sor_user FOREIGN KEY (reviewed_by)
                REFERENCES users (id) ON DELETE SET NULL,
            CONSTRAINT ck_sor_status CHECK (status IN ('pending', 'duplicate', 'both_ok')),
            CONSTRAINT uq_sor_pair UNIQUE (move_id_auto, move_id_manual)
        )
    """))
    op.execute(sa.text("CREATE INDEX IF NOT EXISTS ix_sor_status ON stock_overlap_reviews (status)"))


def downgrade() -> None:
    op.execute(sa.text("DROP TABLE IF EXISTS stock_overlap_reviews"))
