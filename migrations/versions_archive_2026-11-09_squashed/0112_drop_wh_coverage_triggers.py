"""停用 0109 旧覆盖性触发器（v4 批 1b）

0109 的约束是「源单未作废 ⇒ 至少一张未作废的 wh_inbound/outbound/transfer 单据」。
v4 起采购到货 / 供货到货 / 移交**不再生成**入/出库单，改为挂统一移动单
（`wh_movement_links`），旧判据必然误报，故先停用。

新不变量（每张到货挂一张未作废移动单）改由应用层 + 1c 的对账测试守；
若后续要下沉 DB，应重写在 `wh_movement_links` 上，而不是复用本函数。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c9e3f6a1d428"
down_revision: Union[str, None] = "b8d2e5f0c317"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLES = ("wh_inbound_orders", "wh_outbound_orders", "wh_transfer_orders")


def upgrade() -> None:
    for table in _TABLES:
        op.execute(sa.text(f"DROP TRIGGER IF EXISTS trg_{table}_covers_source ON {table}"))
    op.execute(sa.text("DROP FUNCTION IF EXISTS assert_wh_doc_covers_source()"))


def downgrade() -> None:
    """恢复 0109 函数与触发器（仅供回滚到旧模型）。"""
    op.execute(sa.text("""
        CREATE OR REPLACE FUNCTION assert_wh_doc_covers_source() RETURNS trigger
        LANGUAGE plpgsql AS $$
        DECLARE
            v_type text; v_id bigint; v_voided timestamptz; v_alive int;
        BEGIN
            IF TG_OP = 'DELETE' THEN
                v_type := OLD.source_type; v_id := OLD.source_id;
            ELSE
                v_type := NEW.source_type; v_id := NEW.source_id;
            END IF;
            IF v_type IS NULL OR v_id IS NULL THEN RETURN NULL; END IF;
            IF v_type = 'purchase_arrival' THEN
                SELECT voided_at INTO v_voided FROM purchase_arrivals WHERE id = v_id;
            ELSIF v_type = 'supply_arrival' THEN
                SELECT voided_at INTO v_voided FROM supply_shipments WHERE id = v_id;
            ELSIF v_type = 'transfer_record' THEN
                SELECT voided_at INTO v_voided FROM transfer_records WHERE id = v_id;
            ELSE
                RAISE EXCEPTION '未知 source_type=%', v_type USING ERRCODE = '23514';
            END IF;
            IF NOT FOUND OR v_voided IS NOT NULL THEN RETURN NULL; END IF;
            SELECT count(*) INTO v_alive FROM (
                SELECT 1 FROM wh_inbound_orders
                 WHERE source_type = v_type AND source_id = v_id AND status <> 'void'
                UNION ALL
                SELECT 1 FROM wh_outbound_orders
                 WHERE source_type = v_type AND source_id = v_id AND status <> 'void'
                UNION ALL
                SELECT 1 FROM wh_transfer_orders
                 WHERE source_type = v_type AND source_id = v_id AND status <> 'void'
            ) t;
            IF v_alive = 0 THEN
                RAISE EXCEPTION '业务单据 %=% 未作废，但已无未作废的仓库单据', v_type, v_id
                    USING ERRCODE = '23514';
            END IF;
            RETURN NULL;
        END $$;
    """))
    for table in _TABLES:
        op.execute(sa.text(f"DROP TRIGGER IF EXISTS trg_{table}_covers_source ON {table}"))
        op.execute(sa.text(
            f"CREATE CONSTRAINT TRIGGER trg_{table}_covers_source "
            f"AFTER INSERT OR UPDATE OR DELETE ON {table} "
            f"DEFERRABLE INITIALLY DEFERRED "
            f"FOR EACH ROW EXECUTE FUNCTION assert_wh_doc_covers_source()"
        ))
