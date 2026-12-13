"""仓库单据 ↔ 源单「覆盖性」守卫（0109）

不变量
------
**源单未作废 ⇒ 至少存在一张未作废的仓库单据。**

为什么放在数据库层
------------------
应用层已经做了三件事（2026-11-06）：创建点同事务生成、草稿单禁止单独作废/删除、
过账后禁止作废。但那都是「走 API」才生效。脚本、迁移、直接改库仍能制造
「有业务、无单据」的状态 —— 而这类缺口不会当场报错，只会在对账里留下一条差异。

用 **DEFERRABLE INITIALLY DEFERRED** 约束触发器在**事务提交时**判定：
`INSERT 单据 / UPDATE 成 void / 先作废源单` 的语句顺序都不影响结果，只看最终状态。
这样既不限制合法的写入顺序，又让悬空状态在数据库层面无法提交。

反向不变量（源单已作废 ⇒ 单据必须作废）由应用层 `assert_no_live_doc` 保证：
放进数据库会与「源单先作废」的合法顺序冲突，且现有 10 余处调用点已覆盖。

验证方法（手工）
----------------
    BEGIN;
    UPDATE wh_inbound_orders SET status='void' WHERE id=<某张自动生成的活单>;
    COMMIT;   -- 应报 23514：业务单据 purchase_arrival=<id> 未作废，但已无未作废的仓库单据
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "c3d8a1f52e47"
down_revision: Union[str, None] = "f2b7d3c9e614"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_FUNC = """
CREATE OR REPLACE FUNCTION assert_wh_doc_covers_source() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    v_type   text;
    v_id     bigint;
    v_voided timestamptz;
    v_alive  int;
BEGIN
    IF TG_OP = 'DELETE' THEN
        v_type := OLD.source_type;
        v_id   := OLD.source_id;
    ELSE
        v_type := NEW.source_type;
        v_id   := NEW.source_id;
    END IF;

    -- 非联动单据（手工建单，source 为空）：不受本不变量约束
    IF v_type IS NULL OR v_id IS NULL THEN
        RETURN NULL;
    END IF;

    IF v_type = 'purchase_arrival' THEN
        SELECT voided_at INTO v_voided FROM purchase_arrivals WHERE id = v_id;
    ELSIF v_type = 'supply_arrival' THEN
        SELECT voided_at INTO v_voided FROM supply_shipments WHERE id = v_id;
    ELSIF v_type = 'transfer_record' THEN
        SELECT voided_at INTO v_voided FROM transfer_records WHERE id = v_id;
    ELSE
        -- fail-closed：未知来源类型必须立刻暴露，而不是静默放行。
        -- 将来新增源单类型时，忘了在本函数里加分支会在第一次写入时就报错。
        RAISE EXCEPTION
            '未知 source_type=%：新增源单类型时必须同步 assert_wh_doc_covers_source()', v_type
            USING ERRCODE = '23514';
    END IF;

    -- 源单不存在或已作废 ⇒ 不要求覆盖（后者是「撤销整笔」的合法终态）
    IF NOT FOUND OR v_voided IS NOT NULL THEN
        RETURN NULL;
    END IF;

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
        RAISE EXCEPTION
            '业务单据 %=% 未作废，但已无未作废的仓库单据（违反覆盖性不变量）',
            v_type, v_id
            USING ERRCODE = '23514';
    END IF;

    RETURN NULL;
END $$;
"""

_TABLES = ("wh_inbound_orders", "wh_outbound_orders", "wh_transfer_orders")


def upgrade() -> None:
    op.execute(sa.text(_FUNC))
    for table in _TABLES:
        op.execute(sa.text(f'DROP TRIGGER IF EXISTS trg_{table}_covers_source ON {table}'))
        op.execute(sa.text(
            f"CREATE CONSTRAINT TRIGGER trg_{table}_covers_source "
            f"AFTER INSERT OR UPDATE OR DELETE ON {table} "
            f"DEFERRABLE INITIALLY DEFERRED "
            f"FOR EACH ROW EXECUTE FUNCTION assert_wh_doc_covers_source()"
        ))


def downgrade() -> None:
    for table in _TABLES:
        op.execute(sa.text(f'DROP TRIGGER IF EXISTS trg_{table}_covers_source ON {table}'))
    op.execute(sa.text("DROP FUNCTION IF EXISTS assert_wh_doc_covers_source()"))
