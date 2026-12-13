"""0095 编号占用登记表（R-0229 / P1）

背景
----
改造前 `allocate_no` 的占用集合是**扫描业务列现存值**推导的（取最小未占用号）：
删一张单据 = 该号立刻变空，下一次分配优先补洞。于是「删了就回收」是**隐式**发生的，
既不可审计，也无法区分「在用 / 已回收 / 已作废」。

本迁移建立 `number_allocations`（登记表）并**回填存量号**，把占用变成显式状态。

回填口径（必须与 `_used_numbers` 逐字一致）
------------------------------------------
`_used_numbers` 的判定是：列值以「渲染静态段」字面开头，且**剩余部分是纯数字**。
反过来就是本迁移的解析：
    static_prefix = regexp_replace(v, '[0-9]+$', '')
    seq           = (regexp_match(v, '[0-9]+$'))[1]::int
两者互为逆运算 ⇒ `SC-2026-001` 会被归到静态段 `SC-2026-`（与默认模板 `SC-` 不同 scope），
与现机制「新旧格式共存安全」的行为一致。

幂等：建表用 `IF NOT EXISTS`，回填用 `ON CONFLICT (rendered_no) DO NOTHING`。
"""
from typing import Sequence, Union

from alembic import op

revision: str = "c5b8e2f4a917"  # 0095
down_revision: Union[str, None] = "a7c41f9e2b03"  # 0094 hanging fk not null
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# (scope 键, 表, 列, 额外过滤) —— 与 app/numbering_alloc.py::_NO_COLUMNS 一一对应
_SOURCES = (
    ("SO", "supply_shipments", "shipment_no", "kind = 'order'"),
    ("SA", "supply_shipments", "shipment_no", "kind = 'arrive'"),
    ("TR", "transfer_records", "transfer_no", None),
    ("PS", "purchase_signoffs", "signoff_no", None),
    ("PO", "purchase_orders", "order_no", None),
    ("AR", "purchase_arrivals", "arrival_no", None),
    ("SC", "supply_contracts", "contract_no", None),
    ("PC", "purchase_contracts", "contract_no", None),
    ("RC", "supply_collections", "collection_no", None),
    ("PY", "purchase_payments", "payment_no", None),
    ("CR", "commissioning_records", "record_no", None),
    ("CUSTOMER", "customers", "code", None),
    ("SUPPLIER", "suppliers", "code", None),
    ("MATERIAL", "materials", "code", None),
)


def _backfill_sql() -> str:
    parts = []
    for key, tbl, col, extra in _SOURCES:
        where = f"WHERE {col} IS NOT NULL" + (f" AND {extra}" if extra else "")
        parts.append(f"SELECT '{key}' AS template_key, {col} AS v FROM {tbl} {where}")
    src = "\n            UNION ALL ".join(parts)
    return f"""
        WITH src AS (
            {src}
        ), parsed AS (
            SELECT template_key,
                   v AS rendered_no,
                   regexp_replace(v, '[0-9]+$', '') AS static_prefix,
                   (regexp_match(v, '[0-9]+$'))[1]::int AS seq
              FROM src
             WHERE v ~ '[0-9]+$'
        )
        INSERT INTO number_allocations (template_key, rendered_no, static_prefix, seq, state)
        SELECT template_key, rendered_no, static_prefix, seq, 'live'
          FROM parsed
        ON CONFLICT (rendered_no) DO NOTHING
    """


def upgrade() -> None:
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS number_allocations (
            id            SERIAL PRIMARY KEY,
            template_key  VARCHAR(20) NOT NULL,
            rendered_no   VARCHAR(80) NOT NULL,
            static_prefix VARCHAR(60) NOT NULL,
            seq           INTEGER,
            doc_id        INTEGER,
            doc_type      VARCHAR(20),
            state         VARCHAR(12) NOT NULL DEFAULT 'live',
            printed_at    TIMESTAMPTZ,
            recycled_at   TIMESTAMPTZ,
            created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
            CONSTRAINT uq_na_rendered_no UNIQUE (rendered_no),
            CONSTRAINT ck_na_state CHECK (state IN ('live', 'voided', 'recycled')),
            CONSTRAINT ck_na_recycled_not_printed CHECK (state <> 'recycled' OR printed_at IS NULL),
            CONSTRAINT ck_na_seq_positive CHECK (seq IS NULL OR seq > 0)
        )
        """
    )
    op.execute("CREATE INDEX IF NOT EXISTS ix_number_allocations_template_key ON number_allocations (template_key)")
    op.execute("CREATE INDEX IF NOT EXISTS ix_number_allocations_doc_id ON number_allocations (doc_id)")
    op.execute(
        "CREATE INDEX IF NOT EXISTS ix_na_scope_state_seq ON number_allocations (static_prefix, state, seq)"
    )
    op.execute(_backfill_sql())


def downgrade() -> None:
    # 只删表：登记表是「可重建的派生视图」，业务列才是真源（回滚后 allocate_no 会退回扫列）
    op.execute("DROP TABLE IF EXISTS number_allocations")
